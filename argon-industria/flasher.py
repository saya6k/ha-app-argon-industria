"""Runs cc2538-bsl against the Zigbee module, one job at a time."""

import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

import firmware
from serial.tools import list_ports

CP210X = (0x10C4, 0xEA60)
# cc2538-bsl prints the CC2652P as "CC1350", so go by its flash layout instead.
CHIP_SIGNATURE = f"{firmware.FLASH_SIZE >> 10}KB Flash"
# How DTR/RTS reach the reset and boot pins is not documented for this module,
# so the known wirings are tried in turn.
ENTRY_METHODS = {
    "auto-reset circuit": ["--bootloader-sonoff-usb"],
    "direct": [],
    "direct, lines swapped": ["--bootloader-invert-lines"],
}


def ports():
    """Serial ports that can be the module.

    Other radios are left out so that they cannot be reset or erased by mistake.
    """
    found = []
    for port in list_ports.comports():
        if (port.vid, port.pid) == CP210X:
            found.append({"device": port.device, "serial": port.serial_number or "",
                          "product": port.product or "CP210x"})
    return found


class Busy(Exception):
    """Another job is running."""


class Flasher:
    def __init__(self, store, tool=("cc2538-bsl",)):
        self.store = store
        self.tool = list(tool)
        self._lock = threading.Lock()
        self.job = {"action": None, "state": "idle", "step": "", "progress": ""}
        self.log = deque(maxlen=200)

    def status(self):
        return {**self.job, "log": list(self.log)}

    def start(self, action, port, key=None, backup=True):
        if action not in ("check", "backup", "flash"):
            raise ValueError("Unknown action")
        if port not in [p["device"] for p in ports()]:
            raise ValueError("Not a port of the Zigbee module")
        if not self._lock.acquire(blocking=False):
            raise Busy()
        self.log.clear()
        self.job = {"action": action, "state": "running", "step": "", "progress": ""}
        threading.Thread(target=self._work, args=(action, port, key, backup),
                         daemon=True).start()

    def _work(self, action, port, key, backup):
        try:
            with tempfile.TemporaryDirectory() as tmp:
                image = None
                if action == "flash":
                    # Everything that can fail without the module comes first.
                    self._step("Preparing firmware")
                    if key in firmware.CATALOGUE:
                        data = firmware.download(key)
                    else:
                        path = self.store.path(key)
                        data = firmware.to_image(path.name, path.read_bytes())
                    image = Path(tmp) / "image.bin"
                    image.write_bytes(data)
                entry = self._enter(port)
                if action == "backup" or (action == "flash" and backup):
                    self._backup(port, entry, Path(tmp))
                if image:
                    self._step("Writing and verifying")
                    self._run([*entry, "-p", port, "-e", "-w", "-v", str(image)])
            self._finish("done")
        except Exception as err:  # reported in the UI
            self.log.append(f"ERROR: {err}")
            self._finish("failed")
        finally:
            self._lock.release()

    def _step(self, text):
        self.job.update(step=text, progress="")
        self.log.append(f"== {text}")
        print(f"[flasher] {text}", flush=True)

    def _finish(self, state):
        self.job.update(state=state, progress="")
        print(f"[flasher] {self.job['action']} {state}: {self.log[-1]}", flush=True)

    def _enter(self, port):
        """Find the reset wiring; identifying the chip changes nothing on it."""
        for name, args in ENTRY_METHODS.items():
            self._step(f"Entering the bootloader ({name})")
            try:
                output = self._run([*args, "-p", port])
            except RuntimeError:
                continue
            if CHIP_SIGNATURE not in output:
                raise RuntimeError("The chip that answered is not a CC2652P")
            return args
        raise RuntimeError("The module did not enter its bootloader. Nothing was changed.")

    def _backup(self, port, entry, tmp):
        self._step("Backing up the current firmware")
        path = tmp / "backup.bin"
        self._run([*entry, "-p", port, "-r", str(path)])
        data = path.read_bytes()
        firmware.to_image(path.name, data)
        name = f"backup-{time.strftime('%Y%m%d-%H%M%S')}.bin"
        (self.store.root / name).write_bytes(data)
        self.log.append(f"Saved {name}")

    def _run(self, args):
        # No stdin: the tool aborts instead of waiting on a safety question.
        lines = []
        pending = b""
        with subprocess.Popen(
                [*self.tool, *args], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
            while chunk := process.stdout.read1(4096):
                # Progress lines end in \r only.
                *parts, pending = re.split(rb"([\r\n])", pending + chunk)
                for text, end in zip(parts[::2], parts[1::2]):
                    text = text.decode(errors="replace").strip()
                    if not text:
                        continue
                    if end == b"\r":
                        self.job["progress"] = text
                    else:
                        lines.append(text)
                        self.log.append(text)
        if tail := pending.decode(errors="replace").strip():
            lines.append(tail)
            self.log.append(tail)
        if process.returncode != 0:
            raise RuntimeError(lines[-1] if lines else "cc2538-bsl failed")
        return "\n".join(lines)
