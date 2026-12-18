"""Logical brightness/color controller with an optional verified hardware output."""

import math
import threading
from contextlib import contextmanager

MODES = ("default", "reading", "night")


class LightingController:
    def __init__(self, *, write_output=None, write_color=None, colors=None,
                 default=65, reading=85, night=12, fade_seconds=0.3):
        self._levels = {"default": default, "reading": reading, "night": night}
        if not all(math.isfinite(value) and 0 < value <= 100 for value in self._levels.values()):
            raise ValueError("Lighting mode levels must be in (0, 100]")
        self._fade_seconds = self._duration(fade_seconds)
        self._state_lock = threading.Lock()
        self._output_lock = threading.Lock()
        self._write = write_output
        self._write_color = write_color
        self._colors = {}
        if colors is not None:
            if not isinstance(colors, dict) or set(colors) - set(self._levels):
                raise ValueError("colors must map default/reading/night to RGB tuples")
            for color in colors.values():
                self._validate_color(color)
            self._colors = {mode: tuple(color) for mode, color in colors.items()}
        self._brightness = default
        self._on = False
        self._mode = "default"
        default_color = self._colors.get("default")
        self._color = default_color if default_color is not None else (
            (255, 255, 255) if self.simulated else None)
        if self._write is not None:
            self._write(0)
        if self._write_color is not None and default_color is not None:
            self._write_color(default_color)

    @property
    def simulated(self):
        return self._write is None

    @property
    def supports_expression_color(self):
        return self.simulated or (self._write_color is not None and self._color is not None)

    @property
    def mode(self):
        with self._state_lock:
            return self._mode

    def state(self):
        with self._state_lock:
            return {"brightness": self._brightness, "on": self._on}

    def get_brightness(self):
        return self.state()["brightness"]

    @staticmethod
    def _validate_value(value):
        if not math.isfinite(value) or not 0 <= value <= 100:
            raise ValueError("Brightness must be in [0, 100]")

    @staticmethod
    def _validate_color(color):
        if (not isinstance(color, (tuple, list)) or len(color) != 3
                or not all(isinstance(component, int) and 0 <= component <= 255
                           for component in color)):
            raise ValueError("Color must be three integers in [0, 255]")

    @staticmethod
    def _duration(seconds):
        if not math.isfinite(seconds) or not 0 <= seconds <= 30:
            raise ValueError("Lighting fade duration must be in [0, 30]")
        return seconds

    def _write_level(self, level):
        if self._write is not None:
            self._write(level)

    def _apply(self, brightness, on):
        """Write immediately and commit the logical state (used by fade_to)."""
        self._write_level(brightness if on else 0)
        with self._state_lock:
            self._brightness, self._on = brightness, on

    def _ramp(self, level, brightness, on, cancel=None):
        """Fade the output to ``level``, then commit ``brightness``/``on``.

        ``level`` is the physical target (0 when turning off), while
        ``brightness`` is the remembered logical level. Keeping them separate
        lets turn_off fade out without forgetting the next turn_on level.
        """
        token = cancel if cancel is not None else threading.Event()
        if token.is_set():
            return False
        if self._write is not None and self._fade_seconds:
            state = self.state()
            start = state["brightness"] if state["on"] else 0
            steps = math.ceil(self._fade_seconds * 20)
            for step in range(1, steps + 1):
                if token.wait(self._fade_seconds / steps):
                    return False
                current = level if step == steps else start + (level - start) * step / steps
                if step < steps:
                    self._apply(current, current > 0)
        self._write_level(level)
        with self._state_lock:
            self._brightness, self._on = brightness, on
        return True

    def _commit_color(self, color):
        self._validate_color(color)
        self._render_color(color)
        self._color = tuple(color)

    def _render_color(self, color):
        if self._write_color is not None:
            self._write_color(tuple(color))

    @contextmanager
    def temporary_expression(self, preset, *, cancel):
        """Hold the output for a preset without committing its logical state."""
        with self._output_lock:
            if cancel.is_set():
                yield False
                return
            if not self.supports_expression_color:
                raise ValueError("Expression requires a restorable lighting color")
            color = self._color
            state = self.state()
            current_level = state["brightness"] if state["on"] else 0
            if state["on"]:
                target_color = tuple(round((3 * current + tint) / 4)
                                     for current, tint in zip(color, preset.color))
                level = min(100, max(1, current_level + preset.brightness_delta))
            else:
                target_color, level = preset.color, preset.off_brightness
            try:
                self._render_color(target_color)
                self._write_level(level)
                yield True
            finally:
                try:
                    self._render_color(color)
                finally:
                    self._write_level(current_level)

    def turn_off(self, *, cancel=None):
        # Preserve the remembered brightness so turn_on restores it.
        with self._output_lock:
            return self._ramp(0, self.get_brightness(), False, cancel)

    def turn_on(self, *, cancel=None):
        with self._output_lock:
            level = self.get_brightness() or self._levels["default"]
            return self._ramp(level, level, True, cancel)

    def set_brightness(self, value, *, cancel=None):
        self._validate_value(value)
        with self._output_lock:
            return self._ramp(value, value, value > 0, cancel)

    def _adjust(self, delta, cancel):
        if not math.isfinite(delta) or not 1 <= abs(delta) <= 100:
            raise ValueError("Relative adjustment must be in [1, 100]")
        with self._output_lock:
            value = min(100, max(0, self.get_brightness() + delta))
            return self._ramp(value, value, value > 0, cancel)

    def increase_brightness(self, value, *, cancel=None):
        if value < 1:
            raise ValueError("Expected positive brightness adjustment")
        return self._adjust(value, cancel)

    def decrease_brightness(self, value, *, cancel=None):
        if value < 1:
            raise ValueError("Expected positive brightness adjustment")
        return self._adjust(-value, cancel)

    def set_color(self, color):
        """Set a manual color and re-render at the current level if lit."""
        with self._output_lock:
            self._commit_color(color)
            state = self.state()
            if state["on"]:
                self._write_level(state["brightness"])

    def set_mode(self, mode, *, cancel=None):
        if mode not in self._levels:
            raise ValueError(f"Unknown lighting mode: {mode}")
        with self._output_lock:
            if cancel is not None and cancel.is_set():
                return False
            color = self._colors.get(mode)
            if color is not None:
                self._commit_color(color)
            with self._state_lock:
                self._mode = mode
            level = self._levels[mode]
            return self._ramp(level, level, True, cancel)

    def fade_to(self, value, duration=None, *, cancel=None):
        """Local-only fade from the current output level with a cooperative stop."""
        self._validate_value(value)
        seconds = self._fade_seconds if duration is None else self._duration(duration)
        steps = max(1, math.ceil(seconds * 20))
        token = threading.Event() if cancel is None else cancel
        with self._output_lock:
            state = self.state()
            initial = state["brightness"] if state["on"] else 0
            for step in range(1, steps + 1):
                if token.wait(seconds / steps):
                    return False
                level = value if step == steps else initial + (value - initial) * step / steps
                self._apply(level, level > 0)
        return True

    def execute(self, operation, value, *, cancel=None):
        operations = {
            "turn_on": self.turn_on, "turn_off": self.turn_off,
            "set_brightness": self.set_brightness, "increase_brightness": self.increase_brightness,
            "decrease_brightness": self.decrease_brightness,
        }
        modes = {"reading_mode": "reading", "night_mode": "night"}
        if operation in modes:
            return self.set_mode(modes[operation], cancel=cancel)
        if value is None:
            return operations[operation](cancel=cancel)
        return operations[operation](value, cancel=cancel)
