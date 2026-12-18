"""Qwen-TTS-Realtime synthesis with bounded, cancellable PCM playback."""

import asyncio
import base64
import logging
import os
import time
from contextlib import AsyncExitStack, asynccontextmanager
from queue import Empty, Full, Queue
from threading import Event, Thread

from ..ai_config import env_flag

from .realtime import (RealtimeCancelled, RealtimeError, cancellable, connection, endpoint, receive,
                       send, timeout_from_env, wait_for_event)
from .tts import SAMPLE_RATE
from ..behavior.performance import current_trace

logger = logging.getLogger(__name__)
BLOCK_MS = 20
BLOCK_FRAMES = SAMPLE_RATE * BLOCK_MS // 1000
BLOCK_BYTES = BLOCK_FRAMES * 2
SILENCE = bytes(BLOCK_BYTES)


class _Playback:
    """PortAudio consumes complete blocks without waiting for the network."""

    def __init__(self, sd, cancel, initial_blocks, capacity):
        self.sd, self.cancel = sd, cancel
        self.blocks = Queue(capacity)
        self.initial = initial_blocks
        self.eof, self.drained = Event(), Event()
        self.first_output = None
        self.rebuffering = False
        self.underruns = 0
        self.device_underflows = 0
        self.callback_failed = False

    def callback(self, outdata, frames, clock, status):
        if self.cancel.is_set():
            raise self.sd.CallbackAbort
        if frames != BLOCK_FRAMES:
            self.callback_failed = True
            raise self.sd.CallbackAbort
        if status.output_underflow:
            self.device_underflows += 1
        if self.rebuffering and self.blocks.qsize() < self.initial and not self.eof.is_set():
            outdata[:] = SILENCE
            return
        self.rebuffering = False
        try:
            block = self.blocks.get_nowait()
        except Empty:
            if self.eof.is_set():
                raise self.sd.CallbackStop
            self.underruns += 1
            self.rebuffering = True
            outdata[:] = SILENCE
            return
        outdata[:] = block
        if self.first_output is None:
            self.first_output = time.monotonic()


class RealtimeTTS:
    mode = "speaker"

    def __init__(self, url, key, voice, device, *, initial_ms=100, max_ms=2000,
                 connect_timeout=10, timeout=30, reuse=False, preconnect=False, preconnect_ms=3000):
        if not key or not voice:
            raise ValueError("Set TTS_STREAMING_VOICE and TTS_API_KEY or DASHSCOPE_API_KEY")
        if not BLOCK_MS <= initial_ms <= max_ms <= 10000:
            raise ValueError("Invalid TTS initial or maximum buffer length")
        self.url, self.key, self.voice, self.device = url, key, voice, device
        self.capacity = max_ms // BLOCK_MS
        self.initial_blocks = min(self.capacity, (initial_ms + BLOCK_MS - 1) // BLOCK_MS)
        self.connect_timeout, self.timeout, self.reuse = connect_timeout, timeout, reuse
        self._stream = self._playback = None
        if not 0 < preconnect_ms <= 120000:
            raise ValueError("TTS_PRECONNECT_TIMEOUT_MS must be between 1 and 120000")
        self.preconnect_timeout = preconnect_ms / 1000
        self._pending = {}
        self._cleanup = set()
        self._loop = None
        if preconnect:
            self._loop = asyncio.new_event_loop()
            self._thread = Thread(target=self._run_loop, name="lumo-tts")
            self._thread.start()

    def _run_loop(self):
        # Bound select() even on hosts that filter socketpair wakeups.
        def tick():
            self._loop.call_later(.05, tick)

        tick()
        self._loop.run_forever()

    @classmethod
    def from_env(cls, *, reuse=False):
        if os.getenv("TTS_STREAMING_PROVIDER", "qwen_realtime").strip().lower() != "qwen_realtime":
            raise ValueError("TTS_STREAMING_PROVIDER must be qwen_realtime")
        device = os.getenv("TTS_DEVICE", "").strip()
        return cls(
            endpoint(os.getenv("TTS_STREAMING_URL", "").strip(),
                     os.getenv("TTS_BASE_URL", "") or os.getenv("ASR_BASE_URL", ""),
                     os.getenv("TTS_STREAMING_MODEL", "qwen3-tts-flash-realtime")),
            os.getenv("TTS_API_KEY", "").strip() or os.getenv("DASHSCOPE_API_KEY", "").strip(),
            os.getenv("TTS_STREAMING_VOICE", "").strip(),
            int(device) if device else None,
            initial_ms=int(os.getenv("TTS_INITIAL_BUFFER_MS", "100")),
            max_ms=int(os.getenv("TTS_MAX_BUFFER_MS", "2000")),
            connect_timeout=timeout_from_env("TTS_CONNECT_TIMEOUT", 10),
            timeout=timeout_from_env("TTS_STREAMING_TIMEOUT", 30),
            reuse=reuse,
            preconnect=env_flag("TTS_PRECONNECT_ENABLED"),
            preconnect_ms=int(os.getenv("TTS_PRECONNECT_TIMEOUT_MS", "3000")),
        )

    def prepare(self, ticket):
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._prepare, ticket.id, ticket.trace)

    def _prepare(self, key, trace):
        if key not in self._pending:
            self._pending[key] = asyncio.create_task(self._warm(trace))

    async def _warm(self, trace):
        try:
            async with asyncio.timeout(self.preconnect_timeout):
                async with AsyncExitStack() as stack:
                    ws = await stack.enter_async_context(self._session(trace))
                    return stack.pop_all(), ws
        except (TimeoutError, OSError, RealtimeError):
            trace.increment("tts_preconnect_failed")
            return None

    def discard(self, key):
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._schedule_discard, key)

    def _schedule_discard(self, key):
        task = asyncio.create_task(self._discard(key))
        self._cleanup.add(task)
        task.add_done_callback(self._cleanup.discard)

    async def _discard(self, key):
        task = self._pending.pop(key, None)
        if task is not None:
            task.cancel()
            result, = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, tuple):
                await result[0].aclose()

    @asynccontextmanager
    async def _session(self, trace):
        if trace:
            trace.mark_last("tts_connect_started")
        async with connection(self.url, self.key, self.connect_timeout) as ws:
            if trace:
                trace.mark_last("tts_connected")
            async with asyncio.timeout(self.timeout):
                await send(ws, "session.update", session={
                    "voice": self.voice, "mode": "commit", "response_format": "pcm",
                    "sample_rate": SAMPLE_RATE})
                await wait_for_event(ws, "session.updated")
            if trace:
                trace.mark_last("tts_session_updated")
            yield ws

    @asynccontextmanager
    async def _acquire(self, key, trace):
        # Only the audio lane may consume a prepared connection. No replay after commit.
        task = self._pending.get(key)
        if task is not None:
            prepared = await task
            self._pending.pop(key, None)
            if prepared:
                stack, ws = prepared
                async with stack:
                    if getattr(ws, "close_code", None) is None:
                        if trace:
                            trace.increment("tts_preconnect_hit")
                        yield ws
                        return
        async with self._session(trace) as ws:
            yield ws

    def speak(self, text, cancel, interaction_id):
        async def segment():
            yield text

        return self.speak_segments(segment(), cancel, interaction_id)

    def speak_segments(self, segments, cancel, interaction_id):
        if cancel.is_set():
            return False
        import sounddevice as sd

        playback = _Playback(sd, cancel, self.initial_blocks, self.capacity)
        trace = current_trace.get()
        self._playback = playback
        completed = False
        try:
            operation = cancellable(self._stream_speech(segments, playback, trace, interaction_id), cancel.is_set)
            if self._loop is None:
                asyncio.run(operation)
            else:
                asyncio.run_coroutine_threadsafe(operation, self._loop).result()
            completed = True
            return True
        except RealtimeCancelled:
            return False
        except RealtimeError as exc:
            logger.warning("interaction=%s streaming TTS failed: %s", interaction_id, exc)
            raise
        except TimeoutError:
            logger.warning("interaction=%s streaming TTS timed out", interaction_id)
            raise RealtimeError("Streaming TTS timed out; reply is available in the terminal") from None
        finally:
            try:
                if self._stream is not None and not completed:
                    self._stream.abort()
            finally:
                try:
                    if not completed or not self.reuse:
                        self._close_device()
                finally:
                    self._playback = None
                    if trace and playback.first_output is not None:
                        trace.mark("tts_first_output", playback.first_output)
                    if trace and playback.underruns:
                        trace.increment("tts_rebuffers", playback.underruns)
                    if trace and playback.device_underflows:
                        trace.increment("tts_device_underruns", playback.device_underflows)
                    if playback.underruns or playback.device_underflows:
                        logger.info("interaction=%s tts_rebuffers=%s device_underruns=%s",
                                    interaction_id, playback.underruns, playback.device_underflows)

    def _start(self, playback):
        if playback.cancel.is_set():
            raise RealtimeCancelled("Streaming playback cancelled")
        if self._stream is None:
            self._stream = playback.sd.RawOutputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="int16", device=self.device,
                blocksize=BLOCK_FRAMES, latency="low", callback=self._callback, finished_callback=self._finished)
        self._stream.start()

    def _callback(self, *args):
        self._playback.callback(*args)

    def _finished(self):
        self._playback.drained.set()

    async def _stream_speech(self, segments, playback, trace, interaction_id):
        started = False

        def start_if_ready(force=False):
            nonlocal started
            if not started and (force or playback.blocks.qsize() >= playback.initial):
                self._start(playback)
                started = True

        async def enqueue(block):
            async with asyncio.timeout(self.timeout):
                while True:
                    if playback.callback_failed or playback.drained.is_set():
                        raise RealtimeError("Speaker stopped before receiving all streaming audio")
                    try:
                        playback.blocks.put_nowait(block)
                    except Full:
                        await asyncio.sleep(.005)
                    else:
                        start_if_ready()
                        return

        # Wait for approved speech before submitting any text.
        first = await anext(segments, None)
        if first is None:
            return
        if trace:
            trace.mark("tts_requested")
            trace.mark("tts_text_ready")
        async with self._acquire(interaction_id, trace) as ws:
            text = first
            while text is not None:
                await self._synthesize(ws, text, enqueue, trace)
                start_if_ready(force=True)
                async with asyncio.timeout(self.timeout):
                    text = await anext(segments, None)
            playback.eof.set()
            async with asyncio.timeout(self.timeout):
                await send(ws, "session.finish")
                await wait_for_event(ws, "session.finished")

        # Drain is bounded by the queue and the audio device, independent of total speech length.
        async with asyncio.timeout(self.timeout + self.capacity * BLOCK_MS / 1000):
            while not playback.drained.is_set():
                await asyncio.sleep(.01)
        if playback.callback_failed or playback.first_output is None:
            raise RealtimeError("Speaker failed to play streaming audio")
        # PortAudio requires stop() after a callback-completed stream before restarting it.
        self._stream.stop()
        if trace:
            trace.mark("tts_playback_completed")

    async def _synthesize(self, ws, text, enqueue, trace):
        async with asyncio.timeout(self.timeout):
            await send(ws, "input_text_buffer.append", text=text)
            await send(ws, "input_text_buffer.commit")
            if trace:
                trace.mark("tts_text_committed")
        tail = b""
        pcm_received = False
        while True:
            async with asyncio.timeout(self.timeout):
                event = await receive(ws)
            kind = event.get("type")
            if kind == "response.audio.delta":
                try:
                    pcm = base64.b64decode(event["delta"], validate=True)
                except (KeyError, ValueError, TypeError):
                    raise RealtimeError("DashScope returned malformed PCM data") from None
                if len(pcm) % 2:
                    raise RealtimeError("DashScope returned a partial PCM16 sample")
                if not pcm:
                    continue
                if not pcm_received and trace:
                    trace.mark("tts_first_pcm")
                pcm_received = True
                data = tail + pcm
                end = len(data) // BLOCK_BYTES * BLOCK_BYTES
                for offset in range(0, end, BLOCK_BYTES):
                    await enqueue(data[offset:offset + BLOCK_BYTES])
                tail = data[end:]
            elif kind == "response.done":
                response = event.get("response")
                if not pcm_received or not isinstance(response, dict) or response.get("status") != "completed":
                    raise RealtimeError("DashScope did not complete speech synthesis")
                if tail:
                    await enqueue(tail.ljust(BLOCK_BYTES, b"\x00"))
                return
            elif kind == "session.finished":
                raise RealtimeError("DashScope ended before completing speech synthesis")

    async def _shutdown(self):
        for key in list(self._pending):
            await self._discard(key)
        # Drain outstanding cleanup callbacks for already dropped jobs.
        if self._cleanup:
            await asyncio.gather(*self._cleanup, return_exceptions=True)

    def close(self):
        if self._loop is not None:
            loop = self._loop
            try:
                asyncio.run_coroutine_threadsafe(self._shutdown(), loop).result()
            finally:
                loop.call_soon_threadsafe(loop.stop)
                self._thread.join()
                loop.close()
                self._loop = None
        self._close_device()

    def _close_device(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()
