"""Serial daemon and protocol helpers for the Argon Industria UPS."""

import datetime
import os
import queue
import threading
import time
from pathlib import Path

import requests
import serial

BAUD = 115200
CMD_START = 0xFE
CMD_STATUS = 0
CMD_CURRENT = 2
CMD_SET_RTC = 3
CMD_VERSION = 4
CMD_GET_RTC = 5
CMD_SET_WAKE = 6
CMD_GET_WAKE = 7
CMD_ACK = 8
CMD_METER_RESET = 9

RECONNECT_SECONDS = 10
STALE_SECONDS = 30
TICK_SECONDS = 2
UPTIME_GUARD_SECONDS = 120
METER_RESET_DAYS = 30


def bcd_decode(val):
    return (val & 0x0F) + 10 * ((val >> 4) & 0x0F)


def bcd_encode(val):
    if not 0 <= val <= 99:
        raise ValueError(f"BCD value out of range: {val}")
    return (val % 10) + ((val // 10) << 4)


def encode_packet(cmd, payload=b""):
    frame = bytearray([CMD_START, len(payload), cmd, *payload])
    frame.append(sum(frame) & 0xFF)
    return bytes(frame)


def parse_packets(buf):
    """Extract complete, checksum-valid (cmd, payload) packets from buf."""
    packets = []
    while True:
        try:
            start = buf.index(CMD_START)
        except ValueError:
            buf.clear()
            break
        if start:
            del buf[:start]
        if len(buf) < 4:
            break
        length = buf[1]
        total = 4 + length
        if len(buf) < total:
            break
        checksum = sum(buf[:total - 1]) & 0xFF
        if checksum != buf[total - 1]:
            # Advance past this byte so a stray 0xFE never stalls parsing.
            del buf[0]
            continue
        cmd = buf[2]
        payload = bytes(buf[3:total - 1])
        del buf[:total]
        packets.append((cmd, payload))
    return packets


def encode_rtc(dt_utc):
    dt = dt_utc.astimezone(datetime.timezone.utc)
    if not 2000 <= dt.year <= 2099:
        raise ValueError("Year must be between 2000 and 2099")
    return bytes([
        bcd_encode(dt.year - 2000),
        bcd_encode(dt.month),
        bcd_encode(dt.day),
        bcd_encode(dt.hour),
        bcd_encode(dt.minute),
        bcd_encode(dt.second),
    ])


def decode_rtc(payload):
    if len(payload) < 6:
        return None
    year, month, day, hour, minute, second = (bcd_decode(b) for b in payload[:6])
    try:
        return datetime.datetime(
            2000 + year, month, day, hour, minute, second,
            tzinfo=datetime.timezone.utc,
        )
    except ValueError:
        return None


def encode_wake(dt_utc):
    dt = dt_utc.astimezone(datetime.timezone.utc)
    if not 2000 <= dt.year <= 2099:
        raise ValueError("Year must be between 2000 and 2099")
    return bytes([
        bcd_encode(dt.year - 2000),
        bcd_encode(dt.month),
        bcd_encode(dt.day),
        bcd_encode(dt.hour),
        bcd_encode(dt.minute),
    ])


def decode_wake(payload):
    if len(payload) < 5:
        return None
    year, month, day, hour, minute = (bcd_decode(b) for b in payload[:5])
    if month == 0:
        return None
    try:
        return datetime.datetime(
            2000 + year, month, day, hour, minute,
            tzinfo=datetime.timezone.utc,
        )
    except ValueError:
        return None


def host_uptime():
    try:
        return float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def supervisor_shutdown():
    response = requests.post(
        "http://supervisor/host/shutdown",
        headers={"Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}"},
        timeout=10,
    )
    response.raise_for_status()


def _format_utc(dt):
    return dt.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


class Ups:
    """Monitors the Argon Industria UPS over serial and handles low-battery shutdown."""

    def __init__(
        self,
        options,
        data_dir="/data",
        serial_factory=serial.Serial,
        shutdown_fn=supervisor_shutdown,
        uptime_fn=host_uptime,
        clock=time.monotonic,
    ):
        self.enabled = bool(options.get("ups", False))
        self.port = options.get("ups_port", "/dev/ttyACM0")
        self.shutdown_percent = int(options.get("ups_shutdown_percent", 5))
        self.shutdown_delay = int(options.get("ups_shutdown_delay", 60))
        self.auto_meter_reset = bool(options.get("ups_auto_meter_reset", True))
        self._meter_file = Path(data_dir) / "ups_meter_reset.txt"
        self._serial_factory = serial_factory
        self._shutdown_fn = shutdown_fn
        self._uptime_fn = uptime_fn
        self._clock = clock

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._cmd_queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)

        self._state = "starting" if self.enabled else "disabled"
        self._battery = None
        self._on_battery = None
        self._charge_current_ma = None
        self._firmware_version = None
        self._rtc_utc = None
        self._wake_utc = None
        self._shutdown_at = None
        self._shutdown_triggered = False
        self._last_meter_reset = self._load_meter_reset()
        self._last_updated = None
        self._last_rx = None

    @property
    def state(self):
        with self._lock:
            return self._state

    def start(self):
        if self.enabled:
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

    def _set_state(self, state):
        with self._lock:
            changed = state != self._state
            self._state = state
        if changed:
            print(f"[ups] {state}", flush=True)

    def _clear_telemetry(self):
        with self._lock:
            self._battery = None
            self._on_battery = None
            self._charge_current_ma = None
            self._firmware_version = None
            self._rtc_utc = None
            self._wake_utc = None
            self._last_rx = None

    def _load_meter_reset(self):
        try:
            text = self._meter_file.read_text(encoding="utf-8").strip()
            if not text:
                return None
            return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except (OSError, ValueError):
            return None

    def _save_meter_reset(self, dt=None):
        now = dt or datetime.datetime.now(datetime.timezone.utc)
        try:
            self._meter_file.parent.mkdir(parents=True, exist_ok=True)
            self._meter_file.write_text(_format_utc(now) + "\n", encoding="utf-8")
        except OSError as err:
            print(f"[ups] failed to persist meter reset timestamp: {err}", flush=True)
        with self._lock:
            self._last_meter_reset = now

    def _meter_reset_due(self):
        if not self.auto_meter_reset:
            return False
        if self._last_meter_reset is None:
            return True
        now = datetime.datetime.now(datetime.timezone.utc)
        return (now - self._last_meter_reset) > datetime.timedelta(days=METER_RESET_DAYS)

    def _require_connected(self):
        if self.state != "connected":
            raise RuntimeError("UPS is not connected")

    def sync_rtc(self):
        self._require_connected()
        self._cmd_queue.put((CMD_SET_RTC, None))
        self._wake.set()

    def set_wake(self, dt_utc):
        self._require_connected()
        payload = encode_wake(dt_utc)
        self._cmd_queue.put((CMD_SET_WAKE, payload))
        self._wake.set()

    def reset_meter(self):
        self._require_connected()
        self._cmd_queue.put((CMD_METER_RESET, b""))
        self._wake.set()

    def snapshot(self):
        now = self._clock()
        with self._lock:
            if self._on_battery is None or self._battery is None:
                power_status = None
            elif self._on_battery:
                power_status = "battery"
            elif self._battery >= 100:
                power_status = "charged"
            else:
                power_status = "charging"

            if self._shutdown_at is None or self._shutdown_triggered:
                shutdown_in = None
            else:
                shutdown_in = max(0.0, self._shutdown_at - now)

            return {
                "state": self._state,
                "enabled": self.enabled,
                "port": self.port,
                "battery": self._battery,
                "on_battery": self._on_battery,
                "power_status": power_status,
                "charge_current_ma": self._charge_current_ma,
                "firmware_version": self._firmware_version,
                "rtc_utc": _format_utc(self._rtc_utc) if self._rtc_utc else None,
                "wake_utc": _format_utc(self._wake_utc) if self._wake_utc else None,
                "shutdown_percent": self.shutdown_percent,
                "shutdown_delay": self.shutdown_delay,
                "shutdown_in": round(shutdown_in, 1) if shutdown_in is not None else None,
                "shutdown_triggered": self._shutdown_triggered,
                "last_meter_reset": (
                    _format_utc(self._last_meter_reset) if self._last_meter_reset else None
                ),
                "last_updated": self._last_updated,
            }

    def nut_vars(self):
        with self._lock:
            if (
                self._state != "connected"
                or self._battery is None
                or self._on_battery is None
            ):
                return None
            battery = self._battery
            on_battery = self._on_battery
            charge_current_ma = self._charge_current_ma
            firmware_version = self._firmware_version
            rtc_utc = self._rtc_utc

        if on_battery:
            charger = "discharging"
            if self.shutdown_percent > 0 and battery <= self.shutdown_percent:
                status = "OB DISCHRG LB"
            else:
                status = "OB DISCHRG"
        elif battery >= 100:
            charger = "charged"
            status = "OL"
        else:
            charger = "charging"
            status = "OL CHRG"

        data = {
            "device.mfr": "Argon Forty",
            "device.model": "Argon Industria UPS",
            "device.type": "ups",
            "ups.mfr": "Argon Forty",
            "ups.model": "Argon Industria UPS",
            "ups.status": status,
            "battery.charge": str(battery),
            "battery.charger.status": charger,
        }
        if self.shutdown_percent > 0:
            data["battery.charge.low"] = str(self.shutdown_percent)
        if firmware_version is not None:
            data["ups.firmware"] = str(firmware_version)
        if charge_current_ma is not None:
            data["battery.current"] = f"{charge_current_ma / 1000:.3f}"
        if rtc_utc is not None:
            utc = rtc_utc.astimezone(datetime.timezone.utc)
            data["ups.date"] = utc.strftime("%Y/%m/%d")
            data["ups.time"] = utc.strftime("%H:%M:%S")
        return data

    def handle_packet(self, cmd, payload, now=None):
        """Apply one parsed UPS frame. Returns an optional reply frame to write."""
        ts = self._clock() if now is None else now
        reply = None
        with self._lock:
            self._state = "connected"
            self._last_rx = ts
            self._last_updated = _format_utc(datetime.datetime.now(datetime.timezone.utc))
            if cmd == CMD_STATUS and len(payload) >= 2:
                self._battery = min(100, max(0, payload[0]))
                # In argonupsrtcd.py: 0 = AC/charging/charged, non-zero = battery.
                self._on_battery = payload[1] != 0
            elif cmd == CMD_CURRENT and len(payload) >= 2:
                self._charge_current_ma = (payload[0] << 8) | payload[1]
            elif cmd == CMD_VERSION and len(payload) >= 1:
                self._firmware_version = payload[0]
            elif cmd == CMD_GET_RTC:
                parsed = decode_rtc(payload)
                if parsed is not None:
                    self._rtc_utc = parsed
            elif cmd == CMD_GET_WAKE:
                self._wake_utc = decode_wake(payload)
            elif cmd == CMD_ACK:
                reply = encode_packet(CMD_ACK)

        if cmd == CMD_STATUS and len(payload) >= 2:
            self._check_shutdown(ts)
        return reply

    def _check_shutdown(self, now=None):
        ts = self._clock() if now is None else now
        trigger = False
        with self._lock:
            low = (
                self.shutdown_percent > 0
                and self._on_battery is True
                and self._battery is not None
                and self._battery <= self.shutdown_percent
            )
            if not low:
                if self._shutdown_at is not None:
                    print("[ups] low-battery shutdown cancelled", flush=True)
                self._shutdown_at = None
                self._shutdown_triggered = False
                return
            if self._shutdown_at is None:
                self._shutdown_at = ts + self.shutdown_delay
                print(
                    f"[ups] battery at {self._battery}%; shutting down in "
                    f"{self.shutdown_delay}s unless AC returns",
                    flush=True,
                )
            if not self._shutdown_triggered and ts >= self._shutdown_at:
                trigger = True

        if not trigger:
            return
        uptime = self._uptime_fn()
        if uptime < UPTIME_GUARD_SECONDS:
            print(
                f"[ups] deferring shutdown (uptime {uptime:.0f}s < "
                f"{UPTIME_GUARD_SECONDS}s)",
                flush=True,
            )
            return
        with self._lock:
            if self._shutdown_triggered:
                return
            self._shutdown_triggered = True
        print("[ups] critical battery: requesting host shutdown", flush=True)
        try:
            self._shutdown_fn()
        except Exception as err:
            print(f"[ups] host shutdown request failed: {err}", flush=True)
            with self._lock:
                self._shutdown_triggered = False

    def _drain_serial(self, ser, buf):
        chunk = ser.read(1)
        if not chunk:
            return
        data = bytearray(chunk)
        waiting = getattr(ser, "in_waiting", 0)
        if waiting:
            data.extend(ser.read(waiting))
        buf.extend(data)
        for cmd, payload in parse_packets(buf):
            reply = self.handle_packet(cmd, payload)
            if reply is not None:
                ser.write(reply)

    def _send(self, ser, cmd, payload=b""):
        ser.write(encode_packet(cmd, payload))

    def _run_session(self, ser):
        buf = bytearray()
        # Initial handshake / info read.
        init_cmds = [CMD_STATUS, CMD_VERSION, CMD_GET_RTC, CMD_GET_WAKE, CMD_CURRENT]
        if self._meter_reset_due():
            init_cmds.insert(0, CMD_METER_RESET)
        for cmd in init_cmds:
            if self._stop.is_set():
                return
            self._send(ser, cmd)
            if cmd == CMD_METER_RESET:
                self._save_meter_reset()
            self._drain_serial(ser, buf)

        tick = 0
        opened_at = self._clock()
        while not self._stop.is_set():
            sent = False
            while not self._cmd_queue.empty():
                cmd, payload = self._cmd_queue.get_nowait()
                if cmd == CMD_SET_RTC:
                    payload = encode_rtc(datetime.datetime.now(datetime.timezone.utc))
                    self._send(ser, cmd, payload)
                    self._drain_serial(ser, buf)
                    self._send(ser, CMD_GET_RTC)
                elif cmd == CMD_SET_WAKE:
                    self._send(ser, cmd, payload)
                    self._drain_serial(ser, buf)
                    self._send(ser, CMD_GET_WAKE)
                elif cmd == CMD_METER_RESET:
                    self._send(ser, cmd, b"")
                    self._save_meter_reset()
                else:
                    self._send(ser, cmd, payload or b"")
                self._drain_serial(ser, buf)
                sent = True

            if not sent:
                self._send(ser, CMD_STATUS)
                self._drain_serial(ser, buf)
                if tick % 5 == 0:
                    self._send(ser, CMD_CURRENT)
                    self._drain_serial(ser, buf)
                if tick % 30 == 0:
                    self._send(ser, CMD_GET_RTC)
                    self._drain_serial(ser, buf)
                    self._send(ser, CMD_GET_WAKE)
                    self._drain_serial(ser, buf)
                tick += 1

            now = self._clock()
            self._check_shutdown(now)
            with self._lock:
                last_rx = self._last_rx
            if now - (last_rx if last_rx is not None else opened_at) > STALE_SECONDS:
                raise TimeoutError("UPS stopped responding")

            self._wake.wait(TICK_SECONDS)
            self._wake.clear()

    def _run(self):
        while not self._stop.is_set():
            ser = None
            try:
                ser = self._serial_factory(self.port, BAUD, timeout=0.5)
                self._run_session(ser)
            except Exception as err:
                self._clear_telemetry()
                self._set_state(f"error: {err}")
            finally:
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass
            if not self._stop.is_set():
                self._stop.wait(RECONNECT_SECONDS)
