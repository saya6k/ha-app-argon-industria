import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import app as web
import flasher
import firmware
import ups


def make_ups(tmp, shutdown_fn=None, uptime_fn=None, clock=None, **overrides):
    options = {
        "ups": True,
        "ups_port": "/dev/ttyACM0",
        "ups_shutdown_percent": 5,
        "ups_shutdown_delay": 60,
        "ups_auto_meter_reset": True,
    }
    options.update(overrides)
    return ups.Ups(
        options,
        data_dir=tmp,
        shutdown_fn=shutdown_fn or mock.Mock(),
        uptime_fn=uptime_fn or (lambda: 300.0),
        clock=clock or (lambda: 1000.0),
    )


class ProtocolTest(unittest.TestCase):
    def test_bcd_round_trip(self):
        for value in (0, 7, 19, 42, 59, 99):
            with self.subTest(value):
                self.assertEqual(ups.bcd_decode(ups.bcd_encode(value)), value)
        with self.assertRaises(ValueError):
            ups.bcd_encode(100)
        with self.assertRaises(ValueError):
            ups.bcd_encode(-1)

    def test_parse_packets_handles_noise_fragments_and_bad_checksum(self):
        good1 = ups.encode_packet(ups.CMD_STATUS, bytes([85, 0]))
        good2 = ups.encode_packet(ups.CMD_VERSION, bytes([3]))
        bad = bytearray(ups.encode_packet(ups.CMD_STATUS, bytes([10, 1])))
        bad[-1] ^= 0xFF

        buf = bytearray(b"\x00\x11" + bytes(bad) + good1 + good2[:3])
        parsed = ups.parse_packets(buf)
        self.assertEqual(parsed, [(ups.CMD_STATUS, bytes([85, 0]))])
        buf.extend(good2[3:])
        self.assertEqual(ups.parse_packets(buf), [(ups.CMD_VERSION, bytes([3]))])
        self.assertEqual(buf, bytearray())

    def test_rtc_and_wake_encoding(self):
        dt = datetime.datetime(2026, 12, 31, 14, 25, 36, tzinfo=datetime.timezone.utc)
        self.assertEqual(ups.decode_rtc(ups.encode_rtc(dt)), dt)
        wake = dt.replace(second=0)
        self.assertEqual(ups.decode_wake(ups.encode_wake(wake)), wake)
        self.assertIsNone(ups.decode_wake(bytes([0x26, 0x00, 0x01, 0x08, 0x00])))
        self.assertIsNone(ups.decode_rtc(bytes([0x26, 0x13, 0x01, 0x00, 0x00, 0x00])))


class UpsMonitorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_packet_decoding_and_polarity(self):
        monitor = make_ups(self.tmp)
        self.assertIsNone(monitor.nut_vars())

        # AC charging (payload[1] == 0)
        monitor.handle_packet(ups.CMD_STATUS, bytes([65, 0]))
        monitor.handle_packet(ups.CMD_CURRENT, bytes([0x04, 0xB0]))  # 1200 mA
        monitor.handle_packet(ups.CMD_VERSION, bytes([4]))
        dt = datetime.datetime(2026, 5, 6, 7, 8, 9, tzinfo=datetime.timezone.utc)
        monitor.handle_packet(ups.CMD_GET_RTC, ups.encode_rtc(dt))
        monitor.handle_packet(ups.CMD_GET_WAKE, ups.encode_wake(dt))
        self.assertEqual(monitor.handle_packet(ups.CMD_ACK, b""), ups.encode_packet(ups.CMD_ACK))

        snap = monitor.snapshot()
        self.assertEqual(snap["state"], "connected")
        self.assertEqual(snap["battery"], 65)
        self.assertFalse(snap["on_battery"])
        self.assertEqual(snap["power_status"], "charging")
        self.assertEqual(snap["charge_current_ma"], 1200)
        self.assertEqual(snap["firmware_version"], 4)
        self.assertEqual(snap["rtc_utc"], "2026-05-06T07:08:09Z")
        self.assertEqual(snap["wake_utc"], "2026-05-06T07:08:00Z")

        nv = monitor.nut_vars()
        self.assertEqual(nv["ups.status"], "OL CHRG")
        self.assertEqual(nv["battery.charge"], "65")
        self.assertEqual(nv["battery.charger.status"], "charging")
        self.assertEqual(nv["battery.current"], "1.200")
        self.assertEqual(nv["ups.firmware"], "4")
        self.assertEqual(nv["ups.date"], "2026/05/06")
        self.assertEqual(nv["ups.time"], "07:08:09")

        # Charged at 100% (clamped from 105)
        monitor.handle_packet(ups.CMD_STATUS, bytes([105, 0]))
        self.assertEqual(monitor.snapshot()["battery"], 100)
        self.assertEqual(monitor.snapshot()["power_status"], "charged")
        self.assertEqual(monitor.nut_vars()["ups.status"], "OL")
        self.assertEqual(monitor.nut_vars()["battery.charger.status"], "charged")

        # Discharging (payload[1] != 0)
        monitor.handle_packet(ups.CMD_STATUS, bytes([40, 1]))
        self.assertEqual(monitor.snapshot()["power_status"], "battery")
        self.assertEqual(monitor.nut_vars()["ups.status"], "OB DISCHRG")
        self.assertEqual(monitor.nut_vars()["battery.charger.status"], "discharging")

    def test_low_battery_shutdown_countdown_cancel_and_uptime_guard(self):
        now = [100.0]
        uptime = [50.0]
        shutdown = mock.Mock()
        monitor = make_ups(self.tmp, shutdown_fn=shutdown, uptime_fn=lambda: uptime[0],
                           clock=lambda: now[0], ups_shutdown_percent=5, ups_shutdown_delay=60)

        monitor.handle_packet(ups.CMD_STATUS, bytes([5, 1]), now=100.0)
        self.assertEqual(monitor.nut_vars()["ups.status"], "OB DISCHRG LB")
        self.assertEqual(monitor.snapshot()["shutdown_in"], 60.0)
        shutdown.assert_not_called()

        # AC restore cancels countdown.
        now[0] = 130.0
        monitor.handle_packet(ups.CMD_STATUS, bytes([5, 0]), now=130.0)
        self.assertIsNone(monitor.snapshot()["shutdown_in"])

        # Trigger again; blocked while uptime < 120s.
        now[0] = 200.0
        monitor.handle_packet(ups.CMD_STATUS, bytes([4, 1]), now=200.0)
        now[0] = 260.0
        monitor._check_shutdown(now=260.0)
        shutdown.assert_not_called()

        # Once uptime >= 120s, fires exactly once.
        uptime[0] = 180.0
        monitor._check_shutdown(now=261.0)
        monitor._check_shutdown(now=262.0)
        shutdown.assert_called_once()

    def test_shutdown_disabled_when_percent_zero(self):
        shutdown = mock.Mock()
        monitor = make_ups(self.tmp, shutdown_fn=shutdown, clock=lambda: 100.0,
                           ups_shutdown_percent=0, ups_shutdown_delay=0)
        monitor.handle_packet(ups.CMD_STATUS, bytes([1, 1]), now=100.0)
        monitor._check_shutdown(now=500.0)
        shutdown.assert_not_called()
        self.assertIsNone(monitor.snapshot()["shutdown_in"])
        self.assertEqual(monitor.nut_vars()["ups.status"], "OB DISCHRG")

    def test_meter_reset_persistence(self):
        monitor = make_ups(self.tmp)
        self.assertTrue(monitor._meter_reset_due())
        now = datetime.datetime.now(datetime.timezone.utc)
        monitor._save_meter_reset(now)
        self.assertFalse(make_ups(self.tmp)._meter_reset_due())

        old = now - datetime.timedelta(days=31)
        monitor._save_meter_reset(old)
        self.assertTrue(make_ups(self.tmp)._meter_reset_due())
        self.assertFalse(make_ups(self.tmp, ups_auto_meter_reset=False)._meter_reset_due())

    def test_ups_api_endpoints(self):
        monitor = make_ups(self.tmp)
        store = firmware.Store(self.tmp / "fw")
        flash = flasher.Flasher(store)
        display = mock.Mock(**{"state": "running", "preview.return_value": None})
        client = web.create_app(flash, display, ups_monitor=monitor).test_client()
        ingress = {"REMOTE_ADDR": web.INGRESS_IP}
        hdr = {"X-Requested-With": "argon"}

        # Disconnected returns 503 for action endpoints.
        self.assertEqual(client.post("/api/ups/sync-rtc", environ_base=ingress, headers=hdr).status_code, 503)
        self.assertEqual(client.post("/api/ups/meter-reset", environ_base=ingress, headers=hdr).status_code, 503)
        # Missing CSRF header rejected.
        self.assertEqual(client.post("/api/ups/sync-rtc", environ_base=ingress).status_code, 403)
        # Non-ingress rejected.
        self.assertEqual(client.post("/api/ups/sync-rtc", headers=hdr).status_code, 403)

        monitor.handle_packet(ups.CMD_STATUS, bytes([90, 0]))
        status = client.get("/api/status", environ_base=ingress).json
        self.assertEqual(status["ups"]["battery"], 90)
        self.assertEqual(status["nut_port"], 3493)
        self.assertEqual(status["nut_ups"], "argon")

        self.assertEqual(client.post("/api/ups/sync-rtc", environ_base=ingress, headers=hdr).status_code, 200)
        self.assertEqual(client.post("/api/ups/meter-reset", environ_base=ingress, headers=hdr).status_code, 200)
        self.assertEqual(
            client.post("/api/ups/wake", json={"wake_utc": "2027-01-02T03:04:00Z"},
                        environ_base=ingress, headers=hdr).status_code,
            200,
        )
        self.assertEqual(
            client.post("/api/ups/wake", json={"wake_utc": "not-a-date"},
                        environ_base=ingress, headers=hdr).status_code,
            400,
        )
        self.assertEqual(
            client.post("/api/ups/wake", json={"wake_utc": "1999-01-01T00:00:00Z"},
                        environ_base=ingress, headers=hdr).status_code,
            400,
        )


if __name__ == "__main__":
    unittest.main()
