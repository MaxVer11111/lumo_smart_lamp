"""Physical output for the 64-LED WS2812B (8x8) lamp matrix.

This module is designed for a Raspberry Pi. ``rpi_ws281x`` is imported lazily
so previews, tests and the rest of the runtime still work on other machines.

For a first hardware check, run one of these on the Pi (root is required by
rpi-ws281x because it uses DMA/PWM)::

    sudo uv run --extra hardware -m lelamp.lighting.ws2812 --on
    sudo uv run --extra hardware -m lelamp.lighting.ws2812 --off
    sudo uv run --extra hardware -m lelamp.lighting.ws2812 --brightness 30

The LEDs keep their last frame after the process exits, so ``--on`` leaves the
lamp on and ``--off`` leaves it off.
"""

from __future__ import annotations

import argparse
import os

from .controller import LightingController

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
# Warm white reads better as a desk lamp than pure RGB white.
LED_COLOR = (255, 220, 180)


def scale_color(color, level, ceiling=LED_MAX_BRIGHTNESS):
    """Map a 0-100 lighting level to an RGB tuple with a global ceiling.

    ``ceiling`` is expressed on the usual 0-255 scale so it can be lowered
    without changing the logical 0-100 brightness used by the controller.
    """
    level = max(0.0, min(100.0, float(level)))
    ceiling = max(0, min(255, int(ceiling)))
    scale = (level / 100.0) * (ceiling / 255.0)
    return tuple(round(component * scale) for component in color)


class Ws2812Output:
    """Callable ``write_output`` for :class:`LightingController`.

    The controller calls it with 0-100; 0 means off and any positive value
    lights the whole matrix. Pass ``strip`` to inject a fake for tests.
    """

    def __init__(self, *, count=LED_COUNT, pin=LED_PIN, freq_hz=LED_FREQ_HZ,
                 dma=LED_DMA, channel=LED_CHANNEL, invert=LED_INVERT,
                 max_brightness=LED_MAX_BRIGHTNESS, color=LED_COLOR, strip=None):
        if not 1 <= count <= 1024:
            raise ValueError("LED count must be between 1 and 1024")
        if not 0 <= max_brightness <= 255:
            raise ValueError("max_brightness must be between 0 and 255")
        if len(color) != 3 or not all(0 <= component <= 255 for component in color):
            raise ValueError("color must be three components in [0, 255]")
        self.count = count
        self.max_brightness = max_brightness
        self.color = tuple(color)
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

    def __call__(self, level):
        red, green, blue = scale_color(self.color, level, self.max_brightness)
        color = self._Color(red, green, blue) if self._Color is not None else (red, green, blue)
        # WS2812B is a single strip from the library's point of view; the 8x8
        # layout only matters once we draw 2-D patterns.
        for index in range(self.count):
            self._strip.setPixelColor(index, color)
        self._strip.show()

    def close(self):
        self(0)


def controller_from_env(**overrides):
    """Build a physical LightingController from LED_* environment variables."""
    def integer(name, default):
        raw = os.getenv(name, "").strip()
        return int(raw) if raw else default

    def boolean(name, default):
        raw = os.getenv(name, "").strip().lower()
        return default if not raw else raw in ("1", "true", "yes", "on")

    raw_color = os.getenv("LED_COLOR", "").strip()
    if raw_color:
        try:
            color = tuple(int(part) for part in raw_color.split(","))
        except ValueError:
            raise ValueError("LED_COLOR must look like 255,220,180") from None
    else:
        color = LED_COLOR
    options = {
        "count": integer("LED_COUNT", LED_COUNT),
        "pin": integer("LED_PIN", LED_PIN),
        "freq_hz": integer("LED_FREQ_HZ", LED_FREQ_HZ),
        "dma": integer("LED_DMA", LED_DMA),
        "channel": integer("LED_CHANNEL", LED_CHANNEL),
        "invert": boolean("LED_INVERT", LED_INVERT),
        "max_brightness": integer("LED_MAX_BRIGHTNESS", LED_MAX_BRIGHTNESS),
        "color": color,
    }
    options.update(overrides)
    output = Ws2812Output(**options)
    return LightingController(write_output=output, fade_seconds=0.3)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Direct on/off test for the LUMO WS2812B matrix")
    parser.add_argument("--on", action="store_true", help="Turn the whole matrix on")
    parser.add_argument("--off", action="store_true", help="Turn the whole matrix off")
    parser.add_argument("--brightness", type=float, help="Set brightness 0-100")
    parser.add_argument("--count", type=int, default=None, help=f"LED count (default {LED_COUNT})")
    parser.add_argument("--pin", type=int, default=None, help=f"GPIO data pin (default {LED_PIN})")
    args = parser.parse_args(argv)
    if sum((args.on, args.off, args.brightness is not None)) != 1:
        parser.error("Choose exactly one of --on, --off or --brightness")

    overrides = {}
    if args.count is not None:
        overrides["count"] = args.count
    if args.pin is not None:
        overrides["pin"] = args.pin
    controller = controller_from_env(**overrides)
    if args.off:
        controller.turn_off()
    elif args.brightness is not None:
        controller.set_brightness(args.brightness)
    else:
        controller.turn_on()
    print(controller.state())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
