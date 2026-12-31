import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
import app as web
import firmware
import flasher
from test_firmware import image

PORT = {"device": "/dev/ttyUSB0", "serial": "1", "product": "CP2102N"}

# Stands in for cc2538-bsl: records its arguments and answers only to the
# wiring given in argv[2].
FAKE = '''
import sys
log, wiring, chip, dump, *args = sys.argv[1:]
open(log, "a").write(" ".join(args) + "\\n")
used = next((a for a in args if a.startswith("--bootloader")), "none")
if used != wiring:
    sys.exit("ERROR: Can't connect to target.")
print(chip + " Flash, Unknown SRAM, CCFG.BL_CONFIG at 0x00057FD8")
if "-r" in args:
    print(" 0x0: 0x00", end="\\r")
    open(args[-1], "wb").write(open(dump, "rb").read())
'''


class FlasherTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "fake.py").write_text(FAKE)
        (self.tmp / "dump").write_bytes(image())
        self.store = firmware.Store(self.tmp / "store")
        self.key = self.store.add_upload("new.bin", image())
        patcher = mock.patch.object(flasher, "ports", return_value=[PORT])
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_job(self, action, wiring="none", chip="CC1350 PG2.1 (7x7mm): 352KB", **kwargs):
        self.calls = self.tmp / "calls"
        flash = flasher.Flasher(self.store, (
            sys.executable, str(self.tmp / "fake.py"), str(self.calls), wiring, chip,
            str(self.tmp / "dump")))
        flash.start(action, PORT["device"], **kwargs)
        deadline = time.monotonic() + 20
        while flash.status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        return flash.status()

    def erased(self):
        return any("-e" in line.split() for line in
                   self.calls.read_text().splitlines()) if self.calls.exists() else False

    def test_flash_backs_up_then_writes_with_the_wiring_that_answered(self):
        status = self.run_job("flash", key=self.key)
        self.assertEqual(status["state"], "done", status)
        calls = self.calls.read_text().splitlines()
        self.assertEqual(len(calls), 4)  # two wirings tried, backup, write
        self.assertIn(" -r ", calls[2])
        self.assertIn("-e -w -v", calls[3])
        self.assertEqual(len([n for n in self.store.names() if n.startswith("backup-")]), 1)

    def test_check_never_erases(self):
        self.assertEqual(self.run_job("check")["state"], "done")
        self.assertFalse(self.erased())

    def test_nothing_is_erased_when_a_step_before_fails(self):
        cases = {
            "no bootloader": dict(wiring="never", key=self.key),
            "other chip": dict(chip="CC1350 PG2.1 (7x7mm): 128KB", key=self.key),
            "unknown file": dict(key="../x"),
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                self.assertEqual(self.run_job("flash", **kwargs)["state"], "failed")
                self.assertFalse(self.erased())
        (self.tmp / "dump").write_bytes(b"truncated")
        with self.subTest("bad backup"):
            self.assertEqual(self.run_job("flash", key=self.key)["state"], "failed")
            self.assertFalse(self.erased())

    def test_rejects_ports_of_other_devices(self):
        with self.assertRaises(ValueError):
            flasher.Flasher(self.store).start("check", "/dev/ttyACM0")

    def test_api_only_answers_ingress(self):
        flash = flasher.Flasher(self.store)
        client = web.create_app(flash, mock.Mock(**{"state": "running", "preview.return_value": None})).test_client()
        ingress = {"REMOTE_ADDR": web.INGRESS_IP}
        self.assertEqual(client.get("/api/status").status_code, 403)
        self.assertEqual(client.get("/health").status_code, 200)
        self.assertEqual(client.get("/api/status", environ_base=ingress).json["ports"], [PORT])
        body = {"action": "erase", "port": PORT["device"]}
        self.assertEqual(client.post("/api/job", json=body, environ_base=ingress).status_code, 403)
        self.assertEqual(client.post("/api/job", json=body, environ_base=ingress,
                                     headers={"X-Requested-With": "argon"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
