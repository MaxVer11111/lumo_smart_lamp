"""On/off bench test for the 64-pixel WS2812B 8x8 matrix.

Run on the Raspberry Pi as root (rpi-ws281x needs DMA/PWM access)::

    sudo uv run --extra hardware -m lelamp.test.test_led_onoff
    sudo uv run --extra hardware -m lelamp.test.test_led_onoff --brightness 20 --cycles 5

The LEDs keep their last frame after the process exits, so the script ends by
turning everything off. Use ``--dry-run`` on a normal computer to check the
sequence without importing the hardware driver.
"""

import argparse
import time

from lelamp.lighting.controller import MODES, LightingController
from lelamp.lighting.ws2812 import LED_COLOR, LED_COUNT, LED_PIN, controller_from_env


def run(controller, *, cycles, on_seconds, off_seconds, brightness, modes=False):
    controller.set_brightness(brightness)  # also turns the matrix on
    try:
        for cycle in range(1, cycles + 1):
            print(f"cycle {cycle}/{cycles}: ON  brightness={controller.get_brightness():g}")
            time.sleep(on_seconds)
            controller.turn_off()
            print(f"cycle {cycle}/{cycles}: OFF")
            time.sleep(off_seconds)
            controller.turn_on()
        if modes:
            for mode in MODES:
                controller.set_mode(mode)
                print(f"mode {mode}: brightness={controller.get_brightness():g}")
                time.sleep(on_seconds)
        print("Test finished: leaving the matrix OFF")
    finally:
        controller.turn_off()


def main(argv=None):
    try:
        from dotenv import load_dotenv
        load_dotenv(override=False)
    except ImportError:
        pass
    parser = argparse.ArgumentParser(description="Turn the LED matrix on and off in a visible loop")
    parser.add_argument("--cycles", type=int, default=3, help="on/off cycles (default 3)")
    parser.add_argument("--on-seconds", type=float, default=2.0, help="seconds lit per cycle (default 2)")
    parser.add_argument("--off-seconds", type=float, default=1.0, help="seconds dark per cycle (default 1)")
    parser.add_argument("--brightness", type=float, default=30.0, help="logical brightness 0-100 (default 30)")
    parser.add_argument("--modes", action="store_true", help="After on/off, cycle default/reading/night")
    parser.add_argument("--fade-seconds", type=float, default=None, help="Fade duration per change")
    parser.add_argument("--count", type=int, default=None, help=f"LED count (default {LED_COUNT})")
    parser.add_argument("--pin", type=int, default=None, help=f"GPIO data pin (default {LED_PIN})")
    parser.add_argument("--dry-run", action="store_true", help="Check the sequence without hardware")
    args = parser.parse_args(argv)
    if args.cycles < 1:
        parser.error("--cycles must be at least 1")
    if not 0 < args.brightness <= 100:
        parser.error("--brightness must be in (0, 100]")
    if args.on_seconds < 0 or args.off_seconds < 0:
        parser.error("Durations cannot be negative")
    if args.fade_seconds is not None and not 0 <= args.fade_seconds <= 30:
        parser.error("--fade-seconds must be between 0 and 30")

    if args.dry_run:
        controller = LightingController(fade_seconds=0)
        print(f"dry-run: simulated {LED_COUNT} pixels, color={LED_COLOR}")
    else:
        overrides = {key: value for key, value in (("count", args.count), ("pin", args.pin))
                     if value is not None}
        controller = controller_from_env(fade_seconds=args.fade_seconds, **overrides)
        print(f"hardware: {args.count or LED_COUNT} pixels on GPIO{args.pin or LED_PIN}, "
              f"color={LED_COLOR}")

    try:
        run(controller, cycles=args.cycles, on_seconds=args.on_seconds,
            off_seconds=args.off_seconds, brightness=args.brightness, modes=args.modes)
    except KeyboardInterrupt:
        print("Interrupted; turning the matrix off")
        controller.turn_off()
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
