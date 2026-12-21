import asyncio
import base64
import json
import threading
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from lelamp.ai_runtime import AIRuntime
from lelamp.audio.capture import MicrophoneCapture, VADSettings
from lelamp.audio.realtime import RealtimeError
from lelamp.audio.realtime_asr import RealtimeASR, TRANSCRIPTION
from lelamp.audio.realtime_tts import BLOCK_BYTES, RealtimeTTS
from lelamp.behavior.capabilities import CapabilityRegistry
from lelamp.behavior.dispatcher import CommandDispatcher
from lelamp.behavior.manager import BehaviorManager, Interaction
from lelamp.behavior.motion import MockMotion
from lelamp.behavior.performance import Benchmark, Trace, current_trace, summarize_groups
from lelamp.intelligence.intent_router import local_decision
from lelamp.intelligence.llm_client import LLMClient
from lelamp.intelligence.prompts import system_prompt
from lelamp.lighting.controller import LightingController
from test_runtime_v2 import CAPABILITIES, decision, speech
from test_streaming_pipeline import FakeSession, FakeSpeaker


class LatencyTests(unittest.TestCase):
    def test_silence_reset_and_endpoint(self):
        for ms in (400, 500, 600, 620, 800):
            capture = MicrophoneCapture(VADSettings(silence_ms=ms))
            trace = Trace()
            values = [1] * 12 + [0] * 15 + [1] * 8 + [0] * 40
            frames = iter((v, trace.started + (i + 1) * .02) for i, v in enumerate(values))
            capture._utterance(lambda: next(frames), lambda _: None, bool, trace)
            self.assertEqual(trace.snapshot()["counts"]["vad_silence_reset_count"], 1)
            self.assertEqual(trace.snapshot()["metrics"]["endpoint_latency_ms"], ms)

    def test_last_partial_and_legacy_summary(self):
        trace = Trace()
        for t in (1, 2):
            trace.mark_last("asr_last_partial", t)
        trace.mark("endpoint_detected", 3)
        self.assertEqual(trace.snapshot()["metrics"]["last_partial_to_endpoint_ms"], 1000)
        old = dict(label="v2", phase="warm", metrics={}, status="accepted", jobs=[])
        self.assertEqual(summarize_groups([old])["v2"]["warm"]["n"], 1)

    def test_asr_delivers_before_close_without_ids(self):
        release = threading.Event()
        closed = threading.Event()

        async def protocol(ws, event):
            if event["type"] == "session.finish":
                ws.push("input_audio_buffer.committed")
                ws.push(TRANSCRIPTION + "completed", transcript="Final.")
                ws.push("session.finished")

        @asynccontextmanager
        async def connection(*args, **kwargs):
            yield FakeSession(protocol)
            while not release.is_set():
                await asyncio.sleep(.001)
            closed.set()

        provider = RealtimeASR("wss://fake", "test", release_on_finish=True, final_timeout=.5)
        ticket = Interaction("test", float("inf"))
        timer = threading.Timer(2, release.set)
        timer.start()
        try:
            with patch("lelamp.audio.realtime_asr.connection", connection):
                with provider.session(ticket, 20) as session:
                    session.append(bytes(640))
                    self.assertEqual(session.final(), "Final.")
                self.assertFalse(closed.is_set())
        finally:
            timer.cancel()
            release.set()
            provider.close()
        self.assertTrue(closed.is_set())
        self.assertIsNotNone(ticket.trace.snapshot()["metrics"]["asr_cleanup_ms"])

    def test_hundred_turns_release_and_isolate_transcripts(self):
        provider = RealtimeASR("wss://fake", "key", release_on_finish=True)
        bench = Benchmark("stress")
        tts, llm = Mock(spec=["speak"]), Mock(timeout=2)
        tts.speak.return_value = True

        async def stream(*args, **kwargs):
            yield decision()
            yield speech("Hi.")

        llm.stream = stream
        runtime = self.runtime(tts, llm, fast_path=True, local_speech=True, benchmark=bench,
                               asr=provider, capture=Mock(frame_ms=20, vad=True), streaming_asr=True)
        utterances = iter(["Hello.", "Nod."] * 50)

        @asynccontextmanager
        async def connection(*args, **kwargs):
            text = next(utterances)

            async def protocol(ws, event):
                if event["type"] == "session.finish":
                    ws.push(TRANSCRIPTION + "completed", transcript=text)
                    ws.push("session.finished")

            yield FakeSession(protocol)
            await asyncio.sleep(.002)

        with patch("lelamp.audio.realtime_asr.connection", connection):
            try:
                for _ in range(100):
                    result = runtime.voice(0, 1)
                    self.assertEqual(result.status, "accepted")
                    for job in result.jobs:
                        self.assertEqual(job.result(1).status, "success")
            finally:
                provider.close()
                runtime.manager.close()
        self.assertEqual(len(bench.rows), 100)
        self.assertEqual(sum(r["counts"]["local_intent_hit"] for r in bench.rows), 50)
        self.assertTrue(all(r["metrics"]["asr_cleanup_ms"] is not None for r in bench.rows))
        self.assertEqual(tts.speak.call_count, 100)
        self.assertFalse(any(t.name == "lumo-asr" for t in threading.enumerate()))

    def test_fast_path_routes_only_exact_commands(self):
        for text in ("Don't turn off the light.", "If I leave, turn off the light.",
                     "What does wake up mean?", "不要关灯。", "先开灯再关灯。", "Hello."):
            self.assertIsNone(local_decision(text, {}, enabled=True, confirm=True))
        for text in ("开灯", "关灯", "调亮一点", "调暗一点", "醒醒", "点头", "Wake up.", "Turn off the lights!"):
            data = json.loads(local_decision(text, {}, enabled=True, confirm=True))
            self.assertEqual(data["speech"].isascii(), text.isascii())
        self.assertEqual(json.loads(local_decision("stop", {}, enabled=True, confirm=True))["speech"], "")

    def runtime(self, tts, llm, **kwargs):
        motion, lighting = MockMotion(), LightingController()
        registry = CapabilityRegistry(simulated=True, lighting=lighting)
        manager = BehaviorManager(motion, lighting, tts)
        self.addCleanup(manager.close)
        dispatcher = CommandDispatcher(registry, manager, motion, lighting, tts)
        return AIRuntime(llm, registry, dispatcher, manager, streaming_llm=True, output=Mock(), **kwargs)

    def test_light_does_not_wait_for_online_confirmation(self):
        tts, llm = Mock(spec=["speak"]), Mock()
        ready, release = threading.Event(), threading.Event()
        tts.speak.side_effect = lambda *_: ready.set() or release.wait(2)
        runtime = self.runtime(tts, llm, fast_path=True, local_speech=True)
        result = runtime.text("Turn on the lights.")
        try:
            self.assertTrue(ready.wait(1))
            self.assertEqual(result.jobs[0].result(1).status, "success")
            self.assertFalse(result.jobs[1].done())
            self.assertTrue(runtime.registry.lighting.state()["on"])
            llm.stream.assert_not_called()
            self.assertEqual(tts.speak.call_args.args[0], "Sure, turning it on.")
        finally:
            release.set()

    def test_preconnect_and_fallback(self):
        for scenario in ("warm", "failed", "unused", "timeout"):
            with self.subTest(scenario=scenario):
                self.run_preconnect(scenario)

    def run_preconnect(self, scenario):
        ready = threading.Event()
        sent, loops = [], []
        async def protocol(ws, event):
            loops.append(asyncio.get_running_loop())
            if event["type"] == "session.update":
                ready.set()
            if event["type"] == "input_text_buffer.append":
                sent.append(event["text"])
            if event["type"] == "input_text_buffer.commit":
                ws.push("response.audio.delta", delta=base64.b64encode(b"A" * BLOCK_BYTES).decode())
                ws.push("response.done", response={"status": "completed"})
            if event["type"] == "session.finish":
                ws.push("session.finished")

        attempts, closed = [], []
        @asynccontextmanager
        async def connection(*args):
            attempts.append(1)
            try:
                if scenario in ("failed", "timeout") and len(attempts) == 1:
                    ready.set()
                    if scenario == "timeout":
                        await asyncio.Future()
                    raise RealtimeError("failed")
                yield FakeSession(protocol)
            finally:
                closed.append(1)

        async def stream(*args, **kwargs):
            self.assertTrue(ready.wait(1))
            self.assertFalse(sent)
            yield decision()
            if scenario != "unused":
                yield speech("Hello!")

        llm = Mock(timeout=2, stream=stream)
        tts = RealtimeTTS("wss://fake", "key", "test", None, preconnect=True, preconnect_ms=100)
        with patch.dict("sys.modules", sounddevice=FakeSpeaker()), patch(
                "lelamp.audio.realtime_tts.connection", connection):
            try:
                runtime = self.runtime(tts, llm)
                result = runtime.text("Hello!")
                self.assertIn(result.status, ("accepted", "success"))
                for job in result.jobs:
                    self.assertEqual(job.result(2).status, "success")
            finally:
                runtime.manager.close()
                tts.close()
        self.assertEqual(sent, [] if scenario == "unused" else ["Hello!"])
        self.assertEqual(len(attempts), 2 if scenario in ("failed", "timeout") else 1)
        self.assertEqual(attempts, closed)
        self.assertEqual(len(set(loops)), 1)
        self.assertFalse(tts._thread.is_alive())


class ModelTraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_compact_reasoning_and_usage(self):
        async def chunks():
            for delta in ({"reasoning_content": "private", "content": None}, {"content": decision()}, {"content": None}):
                choice = SimpleNamespace(delta=SimpleNamespace(**delta), finish_reason="stop" if delta == {"content": None} else None)
                yield SimpleNamespace(choices=[choice])
            yield SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=125))

        stream = MagicMock()
        stream.__aiter__.side_effect = chunks
        client = Mock()
        client.chat.completions.create = AsyncMock(return_value=stream)
        trace = Trace()
        token = current_trace.set(trace)
        try:
            llm = LLMClient(model="test", async_client=client, thinking="false", compact=True)
            self.assertEqual([s async for s in llm.stream("hello", CAPABILITIES)], [decision()])
            payload = client.chat.completions.create.call_args.kwargs
            self.assertFalse(payload["extra_body"]["enable_thinking"])
            prompt = payload["messages"][0]["content"]
            self.assertIn("newline-delimited", prompt)
            self.assertLess(len(prompt), len(system_prompt(CAPABILITIES, streaming=True)))
        finally:
            current_trace.reset(token)
        row = trace.snapshot()
        self.assertNotIn("private", json.dumps(row))
        self.assertEqual(row["metrics"]["llm_prompt_tokens"], 125)
        self.assertLess(row["events_ms"]["llm_first_reasoning"], row["events_ms"]["llm_first_content"])
