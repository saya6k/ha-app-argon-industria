"""Minimal Network UPS Tools (NUT) TCP server for Home Assistant's NUT integration."""

import socketserver
import threading

UPS_NAME = "argon"
UPS_DESC = "Argon Industria UPS"
PORT = 3493
VER = "Network UPS Tools upsd 2.8.0 (argon1v5)"
NETVER = "1.3"


def _quote(value):
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _build_handler(ups_monitor):
    class NutHandler(socketserver.StreamRequestHandler):
        timeout = 60

        def _send(self, line):
            self.wfile.write((line + "\n").encode("ascii", errors="replace"))
            self.wfile.flush()

        def handle(self):
            while True:
                raw = self.rfile.readline(1024)
                if not raw:
                    break
                line = raw.decode("ascii", errors="ignore").strip()
                if not line:
                    continue
                parts = line.split()
                cmd = parts[0].upper()

                if cmd == "LOGOUT":
                    self._send("OK Goodbye")
                    break
                if cmd in ("USERNAME", "PASSWORD"):
                    self._send("OK")
                elif cmd == "VER":
                    self._send(VER)
                elif cmd == "NETVER":
                    self._send(NETVER)
                elif cmd == "STARTTLS":
                    self._send("ERR FEATURE-NOT-CONFIGURED")
                elif cmd == "INSTCMD":
                    self._send("ERR CMD-NOT-SUPPORTED")
                elif cmd == "GET" and len(parts) >= 3:
                    self._handle_get(parts[1].upper(), parts[2:])
                elif cmd == "LIST" and len(parts) >= 2:
                    self._handle_list(parts[1].upper(), parts[2:])
                else:
                    self._send("ERR UNKNOWN-COMMAND")

        def _handle_get(self, kind, args):
            if kind == "UPSDESC" and len(args) >= 1:
                if args[0] != UPS_NAME:
                    self._send("ERR UNKNOWN-UPS")
                    return
                self._send(f"UPSDESC {UPS_NAME} {_quote(UPS_DESC)}")
            elif kind == "VAR" and len(args) >= 2:
                name, key = args[0], args[1]
                if name != UPS_NAME:
                    self._send("ERR UNKNOWN-UPS")
                    return
                variables = ups_monitor.nut_vars()
                if variables is None:
                    self._send("ERR DRIVER-NOT-CONNECTED")
                    return
                if key not in variables:
                    self._send("ERR VAR-NOT-SUPPORTED")
                    return
                self._send(f"VAR {UPS_NAME} {key} {_quote(variables[key])}")
            else:
                self._send("ERR UNKNOWN-COMMAND")

        def _handle_list(self, kind, args):
            if kind == "UPS":
                self._send("BEGIN LIST UPS")
                self._send(f"UPS {UPS_NAME} {_quote(UPS_DESC)}")
                self._send("END LIST UPS")
            elif kind in ("VAR", "CMD", "RW", "CLIENT") and len(args) >= 1:
                name = args[0]
                if name != UPS_NAME:
                    self._send("ERR UNKNOWN-UPS")
                    return
                if kind == "VAR":
                    variables = ups_monitor.nut_vars()
                    if variables is None:
                        self._send("ERR DRIVER-NOT-CONNECTED")
                        return
                    self._send(f"BEGIN LIST VAR {UPS_NAME}")
                    for key, value in variables.items():
                        self._send(f"VAR {UPS_NAME} {key} {_quote(value)}")
                    self._send(f"END LIST VAR {UPS_NAME}")
                else:
                    self._send(f"BEGIN LIST {kind} {UPS_NAME}")
                    self._send(f"END LIST {kind} {UPS_NAME}")
            else:
                self._send("ERR UNKNOWN-COMMAND")

    return NutHandler


class _ThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class NutServer:
    """Serves Argon Industria UPS variables over TCP using the NUT protocol."""

    def __init__(self, ups_monitor, host="0.0.0.0", port=PORT):
        self._ups = ups_monitor
        self._host = host
        self._requested_port = port
        self._server = None
        self._thread = None

    @property
    def port(self):
        return self._server.server_address[1] if self._server else self._requested_port

    def start(self):
        handler = _build_handler(self._ups)
        self._server = _ThreadingServer((self._host, self._requested_port), handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        print(f"[nut] listening on {self._host}:{self.port} (ups={UPS_NAME})", flush=True)

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3)
