"""Physical output for the 64-LED WS2812B (8x8) lamp matrix.

This module is designed for a Raspberry Pi. ``rpi_ws281x`` is imported lazily
so previews, tests and the rest of the runtime still work on other machines.

For a first hardware check, run one of these on the Pi (root is required by
rpi-ws281x because it uses DMA/PWM)::

    sudo uv run --extra hardware -m lelamp.lighting.ws2812 --on
    sudo uv run --extra hardware -m lelamp.lighting.ws2812 --off
    sudo uv run --extra hardware -m lelamp.lighting.ws2812 --mode reading
    sudo uv run --extra hardware -m lelamp.lighting.ws2812 --brightness 30

The LEDs keep their last frame after the process exits, so ``--on`` leaves the
lamp on and ``--off`` leaves it off.
"""

from __future__ import annotations

import argparse
import math
import os

from dotenv import load_dotenv

from .controller import MODES, LightingController

# 8 x 8 flexible WS2812B matrix = 64 pixels.
LED_COUNT = 64
# GPIO12 / PWM0, matching the existing RGBService. GPIO18 also works and is an
# alternative if GPIO12 is already in use.
LED_PIN = 12
LED_FREQ_HZ = 800_000
LED_DMA = 10
LED_CHANNEL = 0
LED_INVERT = False
# Global ceiling (0-255). Start conservatively: 64 white pixels can draw ~3.8 A.
LED_MAX_BRIGHTNESS = 128
# Linear by default; try 2.0-2.2 after checking the lamp at low levels.
LED_GAMMA = 1.0
LED_FADE_SECONDS = 0.3
# Warm white reads better as a desk lamp than pure RGB white.
LED_COLOR = (255, 220, 180)
LED_READING_COLOR = (220, 235, 255)
LED_NIGHT_COLOR = (255, 150, 60)


def scale_color(color, level, ceiling=LED_MAX_BRIGHTNESS, gamma=LED_GAMMA):
    """Map a 0-100 lighting level to an RGB tuple with a global ceiling.

    ``ceiling`` is expressed on the usual 0-255 scale so it can be lowered
    without changing the logical 0-100 brightness used by the controller.
    ``gamma`` above 1 compresses the low end for a more natural dimming curve.
    """
    if not math.isfinite(gamma) or gamma <= 0:
        raise ValueError("gamma must be positive and finite")
    level = max(0.0, min(100.0, float(level)))
    ceiling = max(0, min(255, int(ceiling)))
    scale = (level / 100.0) ** gamma * (ceiling / 255.0)
    return tuple(round(component * scale) for component in color)


class Ws2812Output:
    """Callable ``write_output`` for :class:`LightingController`.

    The controller calls it with 0-100; 0 means off and any positive value
    lights the whole matrix. Pass ``strip`` to inject a fake for tests.
    """

    def __init__(self, *, count=LED_COUNT, pin=LED_PIN, freq_hz=LED_FREQ_HZ,
                 dma=LED_DMA, channel=LED_CHANNEL, invert=LED_INVERT,
                 max_brightness=LED_MAX_BRIGHTNESS, color=LED_COLOR, gamma=LED_GAMMA,
                 strip=None):
        if not 1 <= count <= 1024:
            raise ValueError("LED count must be between 1 and 1024")
        if not 0 <= max_brightness <= 255:
            raise ValueError("max_brightness must be between 0 and 255")
        if not math.isfinite(gamma) or gamma <= 0:
            raise ValueError("gamma must be positive and finite")
        self.count = count
        self.max_brightness = max_brightness
        self.gamma = gamma
        self.set_color(color)
        self._Color = None
        if strip is None:
            try:
                from rpi_ws281x import Color, PixelStrip
            except ImportError:
                raise RuntimeError(
                    "rpi-ws281x is unavailable. Run on a Raspberry Pi with "
                    "`uv sync --extra hardware` and as root."
                ) from None
            self._Color = Color
            strip = PixelStrip(count, pin, freq_hz, dma, invert, 255, channel)
            strip.begin()
        self._strip = strip
        self(0)

    def set_color(self, color):
        if (not isinstance(color, (tuple, list)) or len(color) != 3
                or not all(isinstance(component, int) and 0 <= component <= 255
                           for component in color)):
            raise ValueError("color must be three integers in [0, 255]")
        self.color = tuple(color)

    def __call__(self, level):
        red, green, blue = scale_color(self.color, level, self.max_brightness, self.gamma)
        color = self._Color(red, green, blue) if self._Color is not None else (red, green, blue)
        # WS2812B is a single strip from the library's point of view; the 8x8
        # layout only matters once we draw 2-D patterns.
        for index in range(self.count):
            self._strip.setPixelColor(index, color)
        self._strip.show()

    def close(self):
        self(0)


def _env_int(name, default):
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def _env_float(name, default):
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else default


def _env_bool(name, default):
    raw = os.getenv(name, "").strip().lower()
    return default if not raw else raw in ("1", "true", "yes", "on")


def _env_color(name, default):
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return tuple(int(part) for part in raw.split(","))
    except ValueError:
        raise ValueError(f"{name} must look like 255,220,180") from None


def controller_from_env(*, fade_seconds=None, **overrides):
    """Build a physical LightingController from LED_* environment variables."""
    options = {
        "count": _env_int("LED_COUNT", LED_COUNT),
        "pin": _env_int("LED_PIN", LED_PIN),
        "freq_hz": _env_int("LED_FREQ_HZ", LED_FREQ_HZ),
        "dma": _env_int("LED_DMA", LED_DMA),
        "channel": _env_int("LED_CHANNEL", LED_CHANNEL),
        "invert": _env_bool("LED_INVERT", LED_INVERT),
        "max_brightness": _env_int("LED_MAX_BRIGHTNESS", LED_MAX_BRIGHTNESS),
        "gamma": _env_float("LED_GAMMA", LED_GAMMA),
    }
    colors = {
        "default": overrides.pop("color", None),
        "reading": _env_color("LED_READING_COLOR", LED_READING_COLOR),
        "night": _env_color("LED_NIGHT_COLOR", LED_NIGHT_COLOR),
    }
    if colors["default"] is None:
        colors["default"] = _env_color("LED_COLOR", LED_COLOR)
    fade = _env_float("LED_FADE_SECONDS", LED_FADE_SECONDS) if fade_seconds is None else fade_seconds
    LightingController._duration(fade)
    for color in colors.values():
        LightingController._validate_color(color)
    options["color"] = colors["default"]
    options.update(overrides)
    output = Ws2812Output(**options)
    return LightingController(write_output=output, write_color=output.set_color,
                              colors=colors, fade_seconds=fade)


def _parse_color(raw):
    try:
        color = tuple(int(part) for part in raw.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("Color must look like 255,220,180") from None
    if len(color) != 3 or not all(0 <= component <= 255 for component in color):
        raise argparse.ArgumentTypeError("Color must be three components in [0, 255]")
    return color


def main(argv=None):
    parser = argparse.ArgumentParser(description="Direct test for the LUMO WS2812B matrix")
    parser.add_argument("--on", action="store_true", help="Turn the whole matrix on")
    parser.add_argument("--off", action="store_true", help="Turn the whole matrix off")
    parser.add_argument("--brightness", type=float, help="Set brightness 0-100")
    parser.add_argument("--mode", choices=MODES, help="Apply a named lighting mode")
    parser.add_argument("--color", type=_parse_color, help="Manual color, e.g. 255,80,0")
    parser.add_argument("--fade-seconds", type=float, help=f"Fade duration (default {LED_FADE_SECONDS})")
    parser.add_argument("--count", type=int, default=None, help=f"LED count (default {LED_COUNT})")
    parser.add_argument("--pin", type=int, default=None, help=f"GPIO data pin (default {LED_PIN})")
    args = parser.parse_args(argv)
    actions = sum((args.on, args.off, args.brightness is not None, args.mode is not None))
    if args.color is not None and args.off:
        parser.error("--color cannot be combined with --off")
    if args.color is not None and args.mode is not None:
        parser.error("--mode already selects a color; drop --color")
    if args.color is not None and actions == 0:
        args.on = True
        actions = 1
    if actions != 1:
        parser.error("Choose exactly one of --on, --off, --brightness, --mode or --color")
    if args.fade_seconds is not None and not 0 <= args.fade_seconds <= 30:
        parser.error("--fade-seconds must be between 0 and 30")
    if args.brightness is not None and not 0 <= args.brightness <= 100:
        parser.error("--brightness must be between 0 and 100")

    load_dotenv(override=False)
    overrides = {}
    if args.count is not None:
        overrides["count"] = args.count
    if args.pin is not None:
        overrides["pin"] = args.pin
    controller = controller_from_env(fade_seconds=args.fade_seconds, **overrides)
    if args.color is not None:
        controller.set_color(args.color)
    if args.off:
        controller.turn_off()
    elif args.mode is not None:
        controller.set_mode(args.mode)
    elif args.brightness is not None:
        controller.set_brightness(args.brightness)
    else:
        controller.turn_on()
    print({**controller.state(), "mode": controller.mode})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
