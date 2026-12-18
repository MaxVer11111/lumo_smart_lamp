"""Schedule one validated decision and forward ordered speech segments."""

import asyncio
import json
from contextlib import aclosing

from ..behavior.performance import current_trace
from ..audio.realtime import RealtimeCancelled, cancellable
from ..audio.speech_buffer import SpeechBuffer
from ..behavior.manager import DispatchResult
from ..intelligence.llm_client import LLMError
from ..intelligence.schemas import InvalidEvent
from ..intelligence.stream_parser import Decision, StreamParser

SUCCESS = ("accepted", "success")


class StreamingTurn:
    def __init__(self, runtime, ticket):
        self.runtime, self.ticket = runtime, ticket
        self.parser = StreamParser()
        self.decision = self.result = self.audio_job = None
        self.buffer = SpeechBuffer()
        self.speech = []

    async def run(self, text, capabilities):
        ticket = self.ticket
        manager = self.runtime.manager
        token = current_trace.set(ticket.trace)
        try:
            async with asyncio.timeout(self.runtime.llm.timeout):
                await cancellable(self._generate(text, capabilities), lambda: not manager.is_current(ticket))
        except RealtimeCancelled:
            # Rejected decisions and a successful stop can invalidate their own
            # ticket. Preserve that outcome rather than reporting a new error.
            if self.result is None or (self.result.status in SUCCESS and not self._stopped()):
                manager.cancel_interaction(ticket)
                return self._result("cancelled", "Interaction interrupted or expired")
        except (InvalidEvent, LLMError, TimeoutError) as exc:
            manager.cancel_interaction(ticket)
            stage = "Invalid behavior stream" if isinstance(exc, InvalidEvent) else "LLM stream failed"
            return self._result("rejected", f"{stage}: {exc}" if str(exc) else stage)
        except Exception as exc:
            manager.cancel_interaction(ticket)
            return self._result("rejected", f"Streaming interaction failed: {type(exc).__name__}")
        finally:
            current_trace.reset(token)
            self.buffer.finish()
            if ticket.cancel.is_set():
                ticket.trace.mark("generation_cancelled")
        return self._result(self.result.status, self.result.detail)

    def _stopped(self):
        return self.decision is not None and self.decision.event.intent == "stop" and (
            self.result is not None and self.result.status in SUCCESS)

    def _result(self, status, detail):
        jobs = self.result.jobs if self.result else ()
        if self.audio_job:
            jobs += (self.audio_job,)
            if status == "success":
                status = "accepted"
        return DispatchResult(status, detail, jobs)

    async def _generate(self, text, capabilities):
        trace = self.ticket.trace
        trace.mark("llm_requested")
        source = self.runtime.llm.stream(text, capabilities, history=self.runtime.session.messages())
        async with aclosing(source) as deltas:
            async for delta in deltas:
                trace.mark("llm_first_token")
                for event in self.parser.feed(delta):
                    if not await self._handle(event):
                        return
        trace.mark("llm_returned")
        for event in self.parser.finish():
            if not await self._handle(event):
                return
        if self.result is None:
            self._dispatch()
        if self.result.status in SUCCESS and self.speech and not self.runtime.incremental_tts:
            await self._speak(" ".join(self.speech))

    async def _handle(self, event):
        if not self.runtime.manager.is_current(self.ticket):
            raise RealtimeCancelled("Interaction expired")
        if isinstance(event, Decision):
            self.ticket.trace.mark("action_decision_received")
            self.decision = event
            if self.runtime.action_first or event.event.intent == "stop":
                self._dispatch()
                return self.result.status in SUCCESS and not self._stopped()
        else:
            self.ticket.trace.mark("speech_first_event")
            self.speech.append(event.text)
            if self.runtime.incremental_tts and self.result and self.result.status in SUCCESS:
                self.runtime.show_reply(event.text)
                await self._speak(event.text)
        return True

    def _dispatch(self):
        raw = json.dumps(self.decision.fields, ensure_ascii=True)
        validated, self.result = self.runtime.dispatcher.dispatch(self.ticket, raw)
        if self.result.status in SUCCESS:
            self.runtime.session.state(self.ticket, "RESPONDING")
        if validated is not None and self.runtime.show_json:
            self.runtime.show_event(raw)

    async def _speak(self, text):
        if self.runtime.dispatcher.tts is None:
            return
        if self.audio_job is None:
            self.ticket.trace.mark("tts_text_ready")
            result = self.runtime.dispatcher.stream_speech(self.ticket, self.decision.event, self.buffer)
            if not result.jobs:
                self.ticket.trace.increment("streaming_speech_unavailable")
                return
            self.audio_job = result.jobs[0]
        await self.buffer.append(text, self.audio_job)
