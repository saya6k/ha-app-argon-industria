import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import oled


def stats(hostname="homeassistant"):
    return mock.Mock(**{
        "cpu.return_value": 100, "memory.return_value": 48.2,
        "temperature.return_value": 61.4, "disk.return_value": (41e9, 116e9),
        "network.return_value": (hostname, "192.168.100.100")})


class OledTest(unittest.TestCase):
    def test_every_page_draws_a_full_frame(self):
        for page in ("clock", "system", "storage", "network"):
            with self.subTest(page):
                image = oled.draw_page(page, stats())
                self.assertEqual((image.size, image.mode), (oled.SIZE, "1"))
                self.assertIsNotNone(image.getbbox())

    def test_disabled_does_not_start(self):
        display = oled.Oled({"oled": False, "oled_pages": ["clock"]})
        display.start()
        self.assertEqual(display.state, "disabled")
        display.stop()


if __name__ == "__main__":
    unittest.main()
