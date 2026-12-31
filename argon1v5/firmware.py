"""Firmware catalogue, validation and storage for the CC2652P."""

import hashlib
import io
import re
import zipfile
from pathlib import Path

import requests
from intelhex import IntelHex

FLASH_SIZE = 0x58000
BL_CONFIG = 0x57FD8  # CCFG word that controls the serial bootloader
MAX_UPLOAD = 2 * 1024 * 1024

# Pinned by hash: a release asset can be replaced after publishing. Only the
# "launchpad" RF switch variant is listed; whether the Argon module matches it
# is not confirmed yet.
CATALOGUE = {
    "zigbee-coordinator": {
        "name": "Zigbee coordinator (Z-Stack 3.x.0, 20250321)",
        "source": "https://github.com/Koenkk/Z-Stack-firmware",
        "url": "https://github.com/Koenkk/Z-Stack-firmware/releases/download/"
               "Z-Stack_3.x.0_coordinator_20250321/"
               "CC1352P2_CC2652P_launchpad_coordinator_20250321.zip",
        "sha256": "66f5d3d20c2ca5375133da6a47b959525e39d707736a4d1b01b44bd95b04273a",
    },
    "thread-rcp": {
        "name": "Thread RCP (OpenThread, 460800 baud, community build 20260828)",
        "source": "https://github.com/jayofelony/ti-ot-rcp-cc2652p",
        "url": "https://github.com/jayofelony/ti-ot-rcp-cc2652p/releases/download/"
               "ot-rcp-20260828-460800/"
               "CC1352P2_CC2652P_launchpad_ot-rcp_460800.hex",
        "sha256": "ab4118e4f15719c41c707baf54f7b2494dd640fbe30a587579b7e7dec8558139",
    },
    "ble-hci": {
        "name": "Bluetooth LE controller (TI host_test, HCI over UART)",
        "source": "https://github.com/TexasInstruments/simplelink-ble5stack-examples",
        "url": "https://raw.githubusercontent.com/TexasInstruments/"
               "simplelink-ble5stack-examples/fcf459a96abd1e9d3fe4383db965c27a00c8f797/"
               "examples/rtos/CC1352P_2_LAUNCHXL/ble5stack/hexfiles/"
               "host_test_app.hex",
        "sha256": "70640bc9f2f8b8eddde6494996e741b3bb1026fdd24e8808ef587bb52d69a13b",
    },
}


class FirmwareError(Exception):
    """The firmware cannot be used."""


def to_image(name, data):
    """Return the full flash image, or raise if it is unsafe to write."""
    if name.lower().endswith(".hex"):
        try:
            parsed = IntelHex(io.StringIO(data.decode("ascii")))
        except Exception as err:
            raise FirmwareError(f"Not a valid Intel HEX file: {err}") from err
        if not len(parsed) or parsed.maxaddr() >= FLASH_SIZE:
            raise FirmwareError("The image does not fit the CC2652P flash")
        image = parsed.tobinstr(start=0, size=FLASH_SIZE)
    else:
        image = data
    if len(image) != FLASH_SIZE:
        raise FirmwareError(
            f"A binary must be a full {FLASH_SIZE}-byte flash image, got {len(image)}")
    if image[:8] == b"\xff" * 8:
        raise FirmwareError("The image has no application at address 0")
    # Without the bootloader and its pin trigger the module could never be
    # flashed over USB again. 0xC5 is TI's "enabled" value for both fields.
    config = int.from_bytes(image[BL_CONFIG:BL_CONFIG + 4], "little")
    if config >> 24 != 0xC5 or config & 0xFF != 0xC5:
        raise FirmwareError(
            f"This image disables the serial bootloader (BL_CONFIG {config:08x})")
    return image


def download(key):
    """Fetch a catalogue entry and return its flash image."""
    entry = CATALOGUE[key]
    response = requests.get(entry["url"], timeout=60)
    response.raise_for_status()
    data = response.content
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise FirmwareError("The downloaded file does not match the pinned SHA-256")
    name = entry["url"].rsplit("/", 1)[1]
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            name = next(n for n in archive.namelist() if n.endswith(".hex"))
            data = archive.read(name)
    return to_image(name, data)


class Store:
    """Uploaded images and backups, kept as full flash images in /data."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def names(self):
        return sorted(p.name for p in self.root.glob("*.bin"))

    def path(self, name):
        if name not in self.names():
            raise FirmwareError("Unknown firmware file")
        return self.root / name

    def add_upload(self, filename, data):
        image = to_image(filename, data)
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).stem).strip("._")
        name = f"upload-{stem or 'firmware'}.bin"
        (self.root / name).write_bytes(image)
        return name
