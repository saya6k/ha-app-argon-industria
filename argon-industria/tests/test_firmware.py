import io
import sys
import tempfile
import unittest
from pathlib import Path

from intelhex import IntelHex

sys.path.insert(0, str(Path(__file__).parent.parent))
import firmware


def image(bl_config=0xC5FE0FC5):
    data = bytearray(b"\xff" * firmware.FLASH_SIZE)
    data[:8] = b"\x00\x40\x01\x20\x01\x00\x00\x00"
    data[firmware.BL_CONFIG:firmware.BL_CONFIG + 4] = bl_config.to_bytes(4, "little")
    return bytes(data)


def as_hex(data, offset=0):
    out = io.StringIO()
    hexfile = IntelHex()
    hexfile.frombytes(data, offset=offset)
    hexfile.write_hex_file(out)
    return out.getvalue().encode()


class FirmwareTest(unittest.TestCase):
    def test_accepts_bin_and_hex(self):
        self.assertEqual(firmware.to_image("a.bin", image()), image())
        self.assertEqual(firmware.to_image("a.HEX", as_hex(image())), image())

    def test_rejects_images_that_lock_the_bootloader(self):
        # Bootloader off, pin trigger off, and CCFG left erased.
        for config in (0x00FE0FC5, 0xC5FE0F00, 0xFFFFFFFF):
            with self.subTest(hex(config)), self.assertRaisesRegex(
                    firmware.FirmwareError, "bootloader"):
                firmware.to_image("a.bin", image(config))

    def test_rejects_bad_files(self):
        for name, data in (("a.bin", b"short"), ("a.hex", b"garbage"), ("a.hex", b"\xff\xfe"),
                           ("a.hex", as_hex(b"1234", firmware.FLASH_SIZE)),
                           ("a.bin", b"\xff" * firmware.FLASH_SIZE)):
            with self.subTest(name), self.assertRaises(firmware.FirmwareError):
                firmware.to_image(name, data)

    def test_store_keeps_uploads_inside_its_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = firmware.Store(tmp)
            name = store.add_upload("../../evil name.hex", as_hex(image()))
            self.assertEqual(name, "upload-evil_name.bin")
            self.assertEqual(store.names(), [name])
            with self.assertRaises(firmware.FirmwareError):
                store.path("../options.json")


if __name__ == "__main__":
    unittest.main()
