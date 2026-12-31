import base64
import io
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import oled
from PIL import Image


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

    def test_only_short_power_key_presses_count(self):
        def event(at, value, kind=1, code=116):
            return oled.INPUT_EVENT.pack(int(at), int(at % 1 * 1e6), kind, code, value)

        press = oled.Press()
        self.assertFalse(press.feed(event(0, 0)))  # released before we were watching
        self.assertFalse(press.feed(event(10, 1)))
        self.assertFalse(press.feed(event(10, 0, kind=0, code=0)))  # sync report
        self.assertTrue(press.feed(event(10.2, 0)))
        self.assertFalse(press.feed(event(20, 1)))
        self.assertFalse(press.feed(event(21, 2)))
        self.assertFalse(press.feed(event(24, 0)))  # held to shut down
        self.assertFalse(press.feed(event(30, 1, code=30)))  # another key
        self.assertFalse(press.feed(event(30.1, 0, code=30)))

    def test_button_events_reach_the_callback(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        pressed = threading.Event()
        thread = threading.Thread(target=oled.watch_button, daemon=True,
                                  args=(pressed.set, pressed.is_set, reader))
        thread.start()
        for at, value in ((1, 1), (2, 0)):
            os.write(writer, oled.INPUT_EVENT.pack(at, 0, 1, 116, value))
        self.assertTrue(pressed.wait(3))
        thread.join(3)
        self.assertFalse(thread.is_alive())

    def test_turns_off_and_button_wakes_it(self):
        display = oled.Oled({"oled": True, "oled_pages": ["clock"],
                             "oled_page_seconds": 0.02, "oled_off_seconds": 0.05})
        device = mock.Mock()
        with mock.patch.object(oled, "Stats"):
            thread = threading.Thread(target=display._show, args=(device,), daemon=True)
            thread.start()
            self.wait_for(lambda: display.state == "sleeping")
            self.wait_for(lambda: display.preview() is None)
            device.hide.assert_called_once()
            device.show.assert_not_called()
            drawn = device.display.call_count
            time.sleep(0.1)
            self.assertEqual(device.display.call_count, drawn)
            display._event.set()
            self.wait_for(lambda: device.show.called and device.display.call_count > drawn)
            display.stop()
            thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_preview_is_the_displayed_frame(self):
        display = oled.Oled({"oled": True, "oled_pages": ["clock"],
                             "oled_page_seconds": 60, "oled_off_seconds": 0})
        self.assertIsNone(display.preview())
        device = mock.Mock()
        with mock.patch.object(oled, "Stats"):
            thread = threading.Thread(target=display._show, args=(device,), daemon=True)
            thread.start()
            self.wait_for(display.preview)
            display.stop()
            thread.join(2)
        prefix, data = display.preview().split(",")
        self.assertEqual(prefix, "data:image/png;base64")
        shown = device.display.call_args.args[0]
        image = Image.open(io.BytesIO(base64.b64decode(data)))
        self.assertEqual(image.convert("1").tobytes(), shown.tobytes())

    def test_button_shows_the_next_page(self):
        display = oled.Oled({"oled": True, "oled_pages": ["clock", "system"],
                             "oled_page_seconds": 60, "oled_off_seconds": 0})
        with mock.patch.object(oled, "Stats"), mock.patch.object(oled, "draw_page") as draw:
            thread = threading.Thread(target=display._show, args=(mock.Mock(),), daemon=True)
            thread.start()
            self.wait_for(lambda: draw.called)
            display._event.set()
            self.wait_for(lambda: draw.call_args.args[0] == "system")
            display.stop()
            thread.join(2)
        self.assertFalse(thread.is_alive())

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_ups_page_draws_all_states(self):
        cases = (
            None,
            {"enabled": True, "state": "error: missing", "battery": None},
            {"enabled": True, "state": "connected", "battery": 68, "on_battery": False,
             "charge_current_ma": 950, "shutdown_in": None},
            {"enabled": True, "state": "connected", "battery": 4, "on_battery": True,
             "charge_current_ma": None, "shutdown_in": 42.3},
        )
        for snap in cases:
            with self.subTest(snap):
                ups_mock = None if snap is None else mock.Mock(**{"snapshot.return_value": snap})
                image = oled.draw_page("ups", stats(), ups=ups_mock)
                self.assertEqual((image.size, image.mode), (oled.SIZE, "1"))
                self.assertIsNotNone(image.getbbox())

    def test_disabled_does_not_start(self):
        display = oled.Oled({"oled": False, "oled_pages": ["clock"]})
        display.start()
        self.assertEqual(display.state, "disabled")
        display.stop()


if __name__ == "__main__":
    unittest.main()
