import asyncio
import json
import threading
import unittest
from unittest.mock import Mock

import httpx
from openai import AsyncOpenAI

from lelamp.ai_runtime import AIRuntime
from lelamp.behavior.capabilities import CapabilityRegistry
from lelamp.behavior.dispatcher import CommandDispatcher
from lelamp.behavior.manager import BehaviorManager
from lelamp.behavior.motion import MockMotion
from lelamp.behavior.performance import Benchmark
from lelamp.intelligence.llm_client import LLMClient, LLMError
from lelamp.intelligence.schemas import InvalidEvent
from lelamp.intelligence.stream_parser import Decision, Speech, StreamParser
from lelamp.lighting.controller import LightingController

CAPABILITIES = {"motions": [], "lighting": None}


def decision(intent="conversation", actions=()):
    return json.dumps({"type": "decision", "intent": intent, "user_emotion": "neutral",
                       "actions": list(actions)}) + "\n"


def speech(text):
    return json.dumps({"type": "speech", "text": text}, ensure_ascii=False) + "\n"


NOD = decision("motion_control", ({"type": "motion", "name": "nod"},))


async def wait_for_thread(event):
    async with asyncio.timeout(1):
        while not event.is_set():
            await asyncio.sleep(.005)


class ParserTests(unittest.TestCase):
    def test_arbitrary_token_boundaries_and_unterminated_last_line(self):
        parser = StreamParser()
        events = []
        for token in NOD + speech("好。").rstrip("\n"):
            events.extend(parser.feed(token))
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], Decision)
        self.assertEqual(list(parser.finish()), [Speech("好。")])

    def test_rejects_untyped_events_duplicates_and_unbounded_output(self):
        for raw in (speech("early"), NOD + NOD, NOD + '{"type":"speech","text":"a","text":"b"}\n',
                    NOD + speech("x" * 241), " " * 4097, NOD + speech("\ud800")):
            with self.subTest(raw=repr(raw[:30])), self.assertRaises(InvalidEvent):
                parser = StreamParser()
                list(parser.feed(raw))
                list(parser.finish())


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_sse_completion_disables_single_object_mode(self):
        payloads = [
            {"choices": [{"index": 0, "delta": {"content": NOD}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]

        async def handle(request):
            body = json.loads(request.content)
            self.assertTrue(body["stream"])
            self.assertNotIn("response_format", body)
            self.assertIn("newline-delimited", body["messages"][0]["content"])
            data = "".join(f"data: {json.dumps(payload)}\n\n" for payload in payloads)
            return httpx.Response(200, text=data + "data: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})

        async with AsyncOpenAI(base_url="http://test.invalid/v1", api_key="test",
                               http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle))) as client:
            llm = LLMClient(model="test", async_client=client, response_format="json_object")
            self.assertEqual([chunk async for chunk in llm.stream("hi", CAPABILITIES)], [NOD])
            payloads.pop()
            with self.assertRaisesRegex(LLMError, "without a completion marker"):
                _ = [chunk async for chunk in llm.stream("hi", CAPABILITIES)]


class RuntimeV2Tests(unittest.TestCase):
    def setUp(self):
        self.motion = Mock(wraps=MockMotion())
        self.lighting = LightingController()
        self.tts = Mock(spec=["speak"])
        self.manager = BehaviorManager(self.motion, self.lighting, self.tts)
        self.addCleanup(self.manager.close)
        self.registry = CapabilityRegistry(simulated=True, lighting=self.lighting)
        self.dispatcher = CommandDispatcher(self.registry, self.manager, self.motion, self.lighting, self.tts)
        self.llm = Mock(timeout=2)
        self.benchmark = Benchmark("v2")

    def runtime(self, **options):
        return AIRuntime(self.llm, self.registry, self.dispatcher, self.manager,
                         streaming_llm=True, output=Mock(), benchmark=self.benchmark, **options)

    def test_motion_and_first_speech_run_before_llm_finishes(self):
        moving, speaking = threading.Event(), threading.Event()
        self.motion.play.side_effect = lambda *_: moving.set() or True
        self.tts.speak.side_effect = lambda *_: speaking.set() or True

        async def stream(*_, **__):
            yield NOD[:-1]
            self.assertFalse(moving.is_set())
            yield "\n" + speech("First sentence.")
            await wait_for_thread(moving)
            await wait_for_thread(speaking)
            yield speech("Second sentence.") + speech("Second sentence.")

        self.llm.stream = stream
        benchmark_recorded = threading.Event()
        add = self.benchmark.add

        def record(row, sequence):
            add(row, sequence)
            benchmark_recorded.set()

        self.benchmark.add = record
        result = self.runtime().text("Could you nod?")
        self.assertEqual(result.status, "accepted")
        self.assertEqual([job.result(1).status for job in result.jobs], ["success", "success"])
        self.assertEqual([call.args[0] for call in self.tts.speak.call_args_list],
                         ["First sentence.", "Second sentence."])
        self.assertTrue(benchmark_recorded.wait(1))
        events = self.benchmark.rows[0]["events_ms"]
        self.assertLess(events["motion_started"], events["llm_returned"])
        self.assertLess(events["tts_started"], events["llm_returned"])

    def test_buffered_mode_waits_for_the_full_reply(self):
        async def stream(*_, **__):
            yield NOD + speech("One.") + speech("Two.")
            self.motion.play.assert_not_called()
            self.tts.speak.assert_not_called()

        self.llm.stream = stream
        result = self.runtime(action_first=False).text("Could you nod?")
        self.assertEqual([job.result(1).status for job in result.jobs], ["success", "success"])
        self.assertEqual(self.tts.speak.call_args.args[0], "One. Two.")

    def test_stop_closes_generation_and_prevents_late_speech(self):
        speaking, closed = threading.Event(), threading.Event()

        def speak(text, token, interaction):
            speaking.set()
            return not token.wait(1)

        async def stream(*_, **__):
            try:
                yield NOD + speech("First.") + speech("Queued.")
                await asyncio.Future()
            finally:
                closed.set()

        self.tts.speak.side_effect = speak
        self.llm.stream = stream
        runtime = self.runtime()
        results = []
        thread = threading.Thread(target=lambda: results.append(runtime.text("Could you nod?")))
        thread.start()
        try:
            self.assertTrue(speaking.wait(1))
            self.assertEqual(runtime.text("停止动作").status, "success")
        finally:
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(closed.is_set())
        self.assertEqual(results[0].status, "cancelled")
        self.assertTrue(self.manager.wait_idle(1))
        self.tts.speak.assert_called_once()

    def test_invalid_action_and_broken_sse_never_replay_motion(self):
        async def stream(*_, **__):
            yield decision("motion_control", ({"type": "motion", "name": "missing"},)) + speech("Oops.")

        self.llm.stream = stream
        runtime = self.runtime()
        self.assertEqual(runtime.text("Do something").status, "rejected")
        self.motion.play.assert_not_called()
        self.tts.speak.assert_not_called()

        moved = threading.Event()
        self.motion.play.side_effect = lambda *_: moved.set() or True

        async def broken(*_, **__):
            yield NOD
            await wait_for_thread(moved)
            raise LLMError("disconnect")

        self.llm.stream = broken
        self.assertEqual(runtime.text("Could you nod?").status, "rejected")
        self.motion.play.assert_called_once()
        self.llm.decide.assert_not_called()

    def test_timeout_closes_the_stream_without_dispatch(self):
        closed = threading.Event()

        async def stream(*_, **__):
            try:
                yield NOD[:-1]
                await asyncio.Future()
            finally:
                closed.set()

        self.llm.timeout = .1
        self.llm.stream = stream
        self.assertEqual(self.runtime().text("Could you nod?").status, "rejected")
        self.assertTrue(closed.is_set())
        self.motion.play.assert_not_called()

    def test_exact_local_controls_and_bounded_conversation_history(self):
        histories = []

        async def stream(*_, history):
            histories.append(history)
            yield decision() + speech("明白。")

        self.llm.stream = stream
        runtime = self.runtime(fast_path=True, history_turns=1, reflex=True)
        lamp = runtime.text("开灯。")
        self.assertEqual(lamp.jobs[0].result(1).status, "success")
        self.assertTrue(self.lighting.state()["on"])
        self.assertFalse(histories)
        for text in ("不要关灯", "“关灯”是什么意思？", "那另一个呢？"):
            result = runtime.text(text)
            self.assertEqual(result.jobs[0].result(1).status, "success")
        self.assertEqual(histories[0], ())
        self.assertEqual(histories[1][0]["content"], "不要关灯")
        self.assertEqual(len(histories[2]), 2)
        self.assertTrue(self.lighting.state()["on"])
        runtime.session.clear()
        self.assertEqual(runtime.session.messages(), ())
