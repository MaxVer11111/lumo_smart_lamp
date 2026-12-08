"""Bounded bridge from the asyncio model stream to the audio writer."""

import asyncio
from queue import Empty, Full, Queue
from threading import Event


class SpeechBuffer:
    def __init__(self):
        self._segments = Queue(maxsize=4)
        self._closed = Event()

    async def append(self, text, job):
        while not job.done():
            try:
                self._segments.put_nowait(text)
            except Full:
                await asyncio.sleep(.01)
            else:
                return

    def finish(self):
        self._closed.set()

    def play(self, tts, cancel, interaction_id):
        if hasattr(tts, "speak_segments"):
            return tts.speak_segments(self._async_segments(cancel), cancel, interaction_id)
        while not cancel.is_set():
            try:
                segment = self._segments.get(timeout=.025)
            except Empty:
                if self._closed.is_set() and self._segments.empty():
                    return True
            else:
                if cancel.is_set() or tts.speak(segment, cancel, interaction_id) is False:
                    return False
        return False

    async def _async_segments(self, cancel):
        while not cancel.is_set():
            try:
                segment = self._segments.get_nowait()
            except Empty:
                if self._closed.is_set() and self._segments.empty():
                    return
                await asyncio.sleep(.01)
            else:
                if not cancel.is_set():
                    yield segment
