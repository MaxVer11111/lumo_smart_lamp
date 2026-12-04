import unittest

from lelamp.lighting.controller import LightingController
from lelamp.lighting.ws2812 import Ws2812Output, scale_color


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

    def test_output_fills_every_pixel(self):
        strip = FakeStrip()
        output = Ws2812Output(strip=strip)
        self.assertEqual(len(strip.pixels), 64)
        self.assertEqual(set(strip.pixels.values()), {(0, 0, 0)})

        output(100)
        self.assertEqual(len(strip.pixels), 64)
        self.assertEqual(set(strip.pixels.values()), {(128, 110, 90)})
        self.assertEqual(strip.shows, 2)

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


class LightingControllerTests(unittest.TestCase):
    def setUp(self):
        self.strip = FakeStrip()
        self.output = Ws2812Output(strip=self.strip)
        self.controller = LightingController(write_output=self.output, fade_seconds=0)

    def level(self):
        # Every pixel receives the same color; recover the applied 0-100 level.
        color = self.strip.pixels[0]
        return color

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
        self.assertEqual(self.level(), scale_color((255, 220, 180), 30))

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

    def test_invalid_values_are_rejected(self):
        with self.assertRaises(ValueError):
            self.controller.set_brightness(-1)
        with self.assertRaises(ValueError):
            self.controller.set_brightness(101)
        with self.assertRaises(ValueError):
            self.controller.increase_brightness(0)


if __name__ == "__main__":
    unittest.main()
