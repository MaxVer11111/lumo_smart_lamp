"""Locally authored autonomous motion and lighting presets."""

import threading
from dataclasses import dataclass

from .performance import mark


@dataclass(frozen=True)
class ExpressionPreset:
    description: str
    motion: str
    color: tuple[int, int, int]
    brightness_delta: int
    off_brightness: int


EXPRESSION_PRESETS = {
    "warm_greeting": ExpressionPreset(
        "Greet the user warmly in LUMO's reply.", "greeting", (255, 190, 120), 5, 8),
    "celebrate": ExpressionPreset(
        "Share excitement when replying to good news.", "excited", (255, 155, 65), 10, 12),
    "gentle_empathy": ExpressionPreset(
        "Express gentle empathy or reassurance in LUMO's reply.", "empathy", (255, 220, 185), -5, 5),
}


class ExpressionPlayback:
    def __init__(self, preset):
        self.preset = preset
        self._condition = threading.Condition()
        self._first_frame = self._lit = self._finished = self._succeeded = False

    def wake(self):
        with self._condition:
            self._condition.notify_all()

    def play_motion(self, player, capability, cancel):
        def first_frame():
            with self._condition:
                mark("expression_motion_first_frame")
                self._first_frame = True
                self._condition.notify_all()
                self._condition.wait_for(lambda: self._lit or cancel.is_set())

        succeeded = False
        try:
            result = player.play(capability, cancel, on_first_frame=first_frame)
            succeeded = result is not False and not cancel.is_set()
            return succeeded
        finally:
            with self._condition:
                mark("expression_motion_finished")
                self._finished = True
                self._succeeded = succeeded
                self._condition.notify_all()

    def play_lighting(self, controller, cancel):
        with self._condition:
            self._condition.wait_for(lambda: self._first_frame or self._finished or cancel.is_set())
            if not self._first_frame or self._finished or cancel.is_set():
                return False
        with controller.temporary_expression(self.preset, cancel=cancel) as shown:
            if not shown:
                return False
            mark("expression_lighting_applied")
            with self._condition:
                self._lit = True
                self._condition.notify_all()
                self._condition.wait_for(lambda: self._finished or cancel.is_set())
                succeeded = self._succeeded and not cancel.is_set()
        mark("expression_lighting_restored")
        return succeeded and not cancel.is_set()
