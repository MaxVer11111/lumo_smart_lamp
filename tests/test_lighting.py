import os
import threading
import unittest
from unittest.mock import Mock, patch

from lelamp.lighting.controller import LightingController
from lelamp.lighting.ws2812 import Ws2812Output, controller_from_env, scale_color

COLORS = {
    "default": (255, 220, 180),
    "reading": (220, 235, 255),
    "night": (255, 150, 60),
}


class FakeStrip:
    def __init__(self):
        self.pixels = {}
        self.shows = 0

    def setPixelColor(self, index, color):
        self.pixels[index] = color

    def show(self):
        self.shows += 1


class Ws2812OutputTests(unittest.TestCase):
    def test_scale_color_maps_level_and_ceiling(self):
        color = (255, 220, 180)
        self.assertEqual(scale_color(color, 0), (0, 0, 0))
        self.assertEqual(scale_color(color, 100), (128, 110, 90))
        self.assertEqual(scale_color(color, 50, ceiling=255), (128, 110, 90))
        self.assertEqual(scale_color(color, 100, ceiling=255), color)

    def test_gamma_compresses_the_low_end(self):
        self.assertEqual(scale_color((255, 255, 255), 50, ceiling=255, gamma=2.0), (64, 64, 64))
        self.assertEqual(scale_color((255, 255, 255), 100, ceiling=255, gamma=2.0), (255, 255, 255))
        with self.assertRaises(ValueError):
            scale_color((255, 255, 255), 50, gamma=0)

    def test_output_fills_every_pixel(self):
        strip = FakeStrip()
        output = Ws2812Output(strip=strip)
        self.assertEqual(len(strip.pixels), 64)
        self.assertEqual(set(strip.pixels.values()), {(0, 0, 0)})

        output(100)
        self.assertEqual(len(strip.pixels), 64)
        self.assertEqual(set(strip.pixels.values()), {(128, 110, 90)})
        self.assertEqual(strip.shows, 2)

    def test_output_uses_the_current_color(self):
        strip = FakeStrip()
        output = Ws2812Output(strip=strip)
        output.set_color((0, 0, 255))
        output(100)
        self.assertEqual(set(strip.pixels.values()), {(0, 0, 128)})

    def test_factory_uses_environment_fade_and_explicit_color(self):
        strip = FakeStrip()
        with patch.dict(os.environ, {"LED_FADE_SECONDS": "0", "LED_COLOR": "0,0,255"}, clear=True):
            controller = controller_from_env(strip=strip, color=(255, 0, 0))
        frames = strip.shows
        controller.set_brightness(100)
        self.assertEqual(strip.shows, frames + 1)
        self.assertEqual(set(strip.pixels.values()), {(128, 0, 0)})

    def test_output_clamps_out_of_range_levels(self):
        strip = FakeStrip()
        output = Ws2812Output(strip=strip)
        output(150)
        high = set(strip.pixels.values())
        output(100)
        self.assertEqual(set(strip.pixels.values()), high)
        output(-5)
        self.assertEqual(set(strip.pixels.values()), {(0, 0, 0)})

    def test_output_rejects_invalid_configuration(self):
        with self.assertRaises(ValueError):
            Ws2812Output(strip=FakeStrip(), count=0)
        with self.assertRaises(ValueError):
            Ws2812Output(strip=FakeStrip(), max_brightness=256)
        with self.assertRaises(ValueError):
            Ws2812Output(strip=FakeStrip(), color=(255, 255))
        with self.assertRaises(ValueError):
            Ws2812Output(strip=FakeStrip(), gamma=0)
        with self.assertRaises(ValueError):
            Ws2812Output(strip=FakeStrip()).set_color((256, 0, 0))


class LightingControllerTests(unittest.TestCase):
    def setUp(self):
        self.strip = FakeStrip()
        self.output = Ws2812Output(strip=self.strip)
        self.controller = LightingController(
            write_output=self.output, write_color=self.output.set_color,
            colors=COLORS, fade_seconds=0)

    def level(self):
        # Every pixel receives the same color; recover the applied RGB value.
        return self.strip.pixels[0]

    def test_turn_on_and_off_preserve_brightness(self):
        self.controller.turn_on()
        on_color = self.level()
        self.assertTrue(self.controller.state()["on"])
        self.assertEqual(self.controller.get_brightness(), 65)

        self.controller.turn_off()
        self.assertFalse(self.controller.state()["on"])
        self.assertEqual(self.level(), (0, 0, 0))
        self.assertEqual(self.controller.get_brightness(), 65)

        self.controller.turn_on()
        self.assertEqual(self.level(), on_color)

    def test_set_brightness_updates_output(self):
        self.controller.set_brightness(30)
        self.assertTrue(self.controller.state()["on"])
        self.assertEqual(self.controller.get_brightness(), 30)
        self.assertEqual(self.level(), scale_color(COLORS["default"], 30))

        self.controller.set_brightness(0)
        self.assertFalse(self.controller.state()["on"])
        self.assertEqual(self.level(), (0, 0, 0))

    def test_relative_brightness_uses_percentage_points(self):
        self.controller.set_brightness(40)
        self.controller.increase_brightness(25)
        self.assertEqual(self.controller.get_brightness(), 65)
        self.controller.decrease_brightness(100)
        self.assertEqual(self.controller.get_brightness(), 0)
        self.assertFalse(self.controller.state()["on"])

    def test_modes_select_level_and_color(self):
        for mode, brightness in (("reading", 85), ("night", 12), ("default", 65)):
            self.controller.set_mode(mode)
            self.assertEqual(self.controller.mode, mode)
            self.assertEqual(self.controller.get_brightness(), brightness)
            self.assertTrue(self.controller.state()["on"])
            self.assertEqual(self.level(), scale_color(COLORS[mode], brightness))

    def test_mode_color_survives_turn_off_and_on(self):
        self.controller.set_mode("night")
        self.controller.turn_off()
        self.assertEqual(self.controller.mode, "night")
        self.assertEqual(self.level(), (0, 0, 0))
        self.controller.turn_on()
        self.assertEqual(self.level(), scale_color(COLORS["night"], 12))

    def test_manual_color_rerenders_while_on(self):
        self.controller.turn_on()
        self.controller.set_color((255, 0, 0))
        self.assertEqual(self.level(), scale_color((255, 0, 0), 65))

    def test_fade_writes_intermediate_levels(self):
        writer = Mock()
        controller = LightingController(write_output=writer, fade_seconds=0.2)
        writer.assert_called_once_with(0)
        controller.set_brightness(100)
        self.assertGreater(writer.call_count, 2)
        self.assertEqual(writer.call_args.args[0], 100)
        self.assertEqual(controller.state(), {"brightness": 100, "on": True})

    def test_cancel_stops_fade_at_the_last_written_level(self):
        cancel = threading.Event()
        levels = []

        def write(level):
            levels.append(level)
            if level:
                cancel.set()

        controller = LightingController(write_output=write, fade_seconds=0.1)
        self.assertFalse(controller.execute("set_brightness", 100, cancel=cancel))
        self.assertEqual(levels, [0, 50])
        self.assertEqual(controller.state(), {"brightness": 50, "on": True})

    def test_turn_off_fades_out_and_keeps_the_level(self):
        writer = Mock()
        controller = LightingController(write_output=writer, fade_seconds=0.2)
        controller.set_brightness(40)
        controller.turn_off()
        self.assertEqual(writer.call_args.args[0], 0)
        self.assertEqual(controller.state(), {"brightness": 40, "on": False})
        controller.turn_on()
        self.assertEqual(writer.call_args.args[0], 40)

    def test_invalid_values_are_rejected(self):
        with self.assertRaises(ValueError):
            self.controller.set_brightness(-1)
        with self.assertRaises(ValueError):
            self.controller.set_brightness(101)
        with self.assertRaises(ValueError):
            self.controller.increase_brightness(0)
        with self.assertRaises(ValueError):
            self.controller.set_mode("party")
        with self.assertRaises(ValueError):
            self.controller.set_color((255, 0))
        with self.assertRaises(ValueError):
            LightingController(colors={"party": (255, 0, 0)})


if __name__ == "__main__":
    unittest.main()
