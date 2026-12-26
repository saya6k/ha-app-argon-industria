"""Status pages on the 128x64 SSD1306 OLED of the Argon ONE V5."""

import os
import socket
import threading
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

SIZE = (128, 64)
I2C_PORT = 1
I2C_ADDRESS = 0x3C
RETRY_SECONDS = 30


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


def draw_page(page, stats, now=None):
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
    return image


class Oled:
    """Keeps the display updated, and reconnects when it is missing."""

    def __init__(self, options):
        self.options = options
        self.state = "starting" if options["oled"] else "disabled"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        if self.options["oled"] and self.options["oled_pages"]:
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

    def _set_state(self, state):
        if state != self.state:
            self.state = state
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
        index = 0
        while True:
            until = time.monotonic() + self.options["oled_page_seconds"]
            page = pages[index % len(pages)]
            while (left := until - time.monotonic()) > 0:
                try:
                    image = draw_page(page, stats)
                except (requests.RequestException, KeyError, ValueError) as err:
                    # Supervisor may be restarting; the display itself is fine.
                    print(f"[oled] {page}: {err}", flush=True)
                    break
                device.display(image)
                if self._stop.wait(min(2, left)):
                    return
            index += 1
            if self._stop.wait(0.05):
                return
