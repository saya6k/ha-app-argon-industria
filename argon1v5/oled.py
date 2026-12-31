"""Status pages on the 128x64 SSD1306 OLED of the Argon ONE V5."""

import base64
import io
import os
import select
import socket
import struct
import threading
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

SIZE = (128, 64)
I2C_PORT = 1
I2C_ADDRESS = 0x3C
RETRY_SECONDS = 30
# The case button is the Pi 5's own power key, not GPIO 4 as in Argon's script.
BUTTON = "/dev/input/by-path/platform-pwr_button-event"
INPUT_EVENT = struct.Struct("llHHi")  # seconds, microseconds, type, code, value
KEY_EVENT = (1, 116)  # EV_KEY, KEY_POWER
# Home Assistant OS ignores short presses and shuts down on long ones.
MAX_PRESS_SECONDS = 2


def font(size):
    return ImageFont.load_default(size)


def cpu_times():
    # /proc/stat and /proc/meminfo are host-wide inside a container.
    values = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
    return sum(values), values[3] + values[4]


class Stats:
    def __init__(self):
        self._cpu = cpu_times()

    def cpu(self):
        total, idle = cpu_times()
        d_total, d_idle = total - self._cpu[0], idle - self._cpu[1]
        self._cpu = (total, idle)
        return 100 * (1 - d_idle / d_total) if d_total else 0

    @staticmethod
    def memory():
        info = dict(line.split(":") for line in
                    Path("/proc/meminfo").read_text().splitlines())
        total, free = (int(info[k].split()[0]) for k in ("MemTotal", "MemAvailable"))
        return 100 * (1 - free / total)

    @staticmethod
    def temperature():
        return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000

    @staticmethod
    def disk():
        # /data is on the HAOS data partition.
        stat = os.statvfs("/data")
        total = stat.f_blocks * stat.f_frsize
        used = total - stat.f_bfree * stat.f_frsize
        return used, total

    @staticmethod
    def network():
        def info(path):
            response = requests.get(
                f"http://supervisor/{path}/info", timeout=5,
                headers={"Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}"})
            response.raise_for_status()
            return response.json()["data"]

        address = "-"
        for interface in info("network")["interfaces"]:
            if interface.get("primary") and interface["ipv4"]["address"]:
                address = interface["ipv4"]["address"][0].split("/")[0]
        return info("host").get("hostname") or socket.gethostname(), address


def _bar(draw, y, label, percent, text):
    draw.text((0, y - 2), label, font=font(12), fill=1)
    draw.rectangle((32, y, 88, y + 10), outline=1)
    draw.rectangle((32, y, 32 + round(56 * min(max(percent, 0), 100) / 100), y + 10), fill=1)
    draw.text((127, y - 2), text, font=font(12), fill=1, anchor="ra")


def _fit(draw, text, size):
    while size > 8 and draw.textlength(text, font=font(size)) > SIZE[0]:
        size -= 1
    return font(size)


def draw_page(page, stats, now=None, ups=None):
    image = Image.new("1", SIZE)
    draw = ImageDraw.Draw(image)
    if page == "clock":
        now = now or time.localtime()
        draw.text((64, 26), time.strftime("%H:%M", now), font=font(42), fill=1, anchor="mm")
        draw.text((64, 63), time.strftime("%a %Y-%m-%d", now), font=font(13), fill=1, anchor="mb")
    elif page == "system":
        cpu, memory = stats.cpu(), stats.memory()
        temperature = stats.temperature()
        _bar(draw, 4, "CPU", cpu, f"{cpu:.0f}%")
        _bar(draw, 26, "RAM", memory, f"{memory:.0f}%")
        _bar(draw, 48, "TMP", temperature, f"{temperature:.0f}°C")
    elif page == "storage":
        used, total = stats.disk()
        percent = 100 * used / total
        draw.text((0, 0), "Storage", font=font(13), fill=1)
        draw.text((127, 0), f"{percent:.0f}%", font=font(13), fill=1, anchor="ra")
        draw.rectangle((0, 22, 127, 38), outline=1)
        draw.rectangle((0, 22, round(127 * percent / 100), 38), fill=1)
        draw.text((64, 62), f"{used / 1e9:.0f} / {total / 1e9:.0f} GB",
                  font=font(14), fill=1, anchor="mb")
    elif page == "network":
        hostname, address = stats.network()
        draw.text((64, 16), hostname, font=_fit(draw, hostname, 16), fill=1, anchor="mm")
        draw.text((64, 46), address, font=_fit(draw, address, 20), fill=1, anchor="mm")
    elif page == "ups":
        snap = ups.snapshot() if ups is not None else None
        if snap and snap.get("state") == "connected" and snap.get("battery") is not None:
            percent = snap["battery"]
            if snap.get("shutdown_in") is not None:
                badge = "LOW!"
            elif snap.get("on_battery"):
                badge = "BATT"
            elif percent >= 100:
                badge = "FULL"
            else:
                badge = "CHRG"
            draw.text((0, 0), "UPS", font=font(13), fill=1)
            draw.text((64, 0), badge, font=font(13), fill=1, anchor="ma")
            draw.text((127, 0), f"{percent}%", font=font(13), fill=1, anchor="ra")
            draw.rectangle((0, 22, 127, 38), outline=1)
            draw.rectangle((0, 22, round(127 * min(max(percent, 0), 100) / 100), 38), fill=1)
            if snap.get("shutdown_in") is not None:
                bottom = f"Off in {int(snap['shutdown_in'])}s"
            elif not snap.get("on_battery") and snap.get("charge_current_ma") is not None:
                bottom = f"AC {snap['charge_current_ma']} mA"
            elif snap.get("on_battery"):
                bottom = "On Battery"
            else:
                bottom = "AC Power"
            draw.text((64, 62), bottom, font=font(14), fill=1, anchor="mb")
        else:
            label = "Disabled" if (snap is None or not snap.get("enabled")) else "Offline"
            draw.text((64, 18), "UPS", font=font(16), fill=1, anchor="mm")
            draw.text((64, 46), label, font=font(18), fill=1, anchor="mm")
    return image


class Press:
    """Tells short presses from holding the button to shut down."""

    def __init__(self):
        self._since = None

    def feed(self, data):
        seconds, microseconds, kind, code, value = INPUT_EVENT.unpack(data)
        if (kind, code) != KEY_EVENT or value == 2:  # 2: autorepeat
            return False
        now = seconds + microseconds / 1e6
        since, self._since = self._since, now if value else None
        return not value and since is not None and now - since < MAX_PRESS_SECONDS


def watch_button(callback, stopped, path=BUTTON):
    press = Press()
    with open(path, "rb", buffering=0) as device:
        print("[button] ready", flush=True)
        while not stopped():
            if select.select([device], [], [], 1)[0] and press.feed(
                    device.read(INPUT_EVENT.size)):
                callback()


class Oled:
    """Keeps the display updated, and reconnects when it is missing."""

    def __init__(self, options, ups=None):
        self.options = options
        self._ups = ups
        self.state = "starting" if options["oled"] else "disabled"
        self._frame = None  # what the panel shows, None while it is dark
        self._stop = threading.Event()
        self._event = threading.Event()  # button press or stop
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        if self.options["oled"] and self.options["oled_pages"]:
            self._thread.start()
            threading.Thread(target=self._watch_button, daemon=True).start()

    def stop(self):
        self._stop.set()
        self._event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

    def preview(self):
        """Return the displayed frame as a PNG data URL, or None."""
        frame = self._frame
        if frame is None:
            return None
        png = io.BytesIO()
        frame.save(png, "PNG")
        return "data:image/png;base64," + base64.b64encode(png.getvalue()).decode()

    def _watch_button(self):
        try:
            watch_button(self._event.set, self._stop.is_set)
        except Exception as err:  # the display works without the button
            print(f"[button] not available: {err}", flush=True)

    def _set_state(self, state):
        if state != self.state:
            self.state = state
            if state != "running":
                self._frame = None
            print(f"[oled] {state}", flush=True)

    def _open(self):
        from luma.core.interface.serial import i2c
        from luma.oled.device import ssd1306
        device = ssd1306(i2c(port=I2C_PORT, address=I2C_ADDRESS))
        device.contrast(self.options["oled_contrast"])
        return device

    def _run(self):
        while not self._stop.is_set():
            if not Path(f"/dev/i2c-{I2C_PORT}").exists():
                self._set_state("no-i2c")
            else:
                try:
                    device = self._open()
                    self._set_state("running")
                    self._show(device)
                    device.cleanup()  # blank the panel on stop
                    return
                except Exception as err:
                    self._set_state(f"error: {err}")
            self._stop.wait(RETRY_SECONDS)

    def _show(self, device):
        stats = Stats()
        pages = self.options["oled_pages"]
        off_seconds = self.options["oled_off_seconds"]
        index = 0
        shown_since = time.monotonic()
        while not self._stop.is_set():
            pressed = self._show_page(device, pages[index % len(pages)], stats)
            if pressed:
                shown_since = time.monotonic()
            elif off_seconds and time.monotonic() - shown_since >= off_seconds:
                device.hide()
                self._set_state("sleeping")
                self._wait(None)
                device.show()
                self._set_state("running")
                shown_since = time.monotonic()
            index += 1

    def _show_page(self, device, page, stats):
        """Show a page for its time. Return True if the button ended it."""
        until = time.monotonic() + self.options["oled_page_seconds"]
        while (left := until - time.monotonic()) > 0:
            try:
                frame = draw_page(page, stats, ups=self._ups)
                device.display(frame)
                self._frame = frame
            except (requests.RequestException, KeyError, ValueError) as err:
                # Supervisor may be restarting; the display itself is fine.
                print(f"[oled] {page}: {err}", flush=True)
                return self._wait(1)
            if self._wait(min(2, left)):
                return True
        return False

    def _wait(self, seconds):
        pressed = self._event.wait(seconds)
        self._event.clear()
        return pressed
