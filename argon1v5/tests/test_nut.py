import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import nut


def send_commands(port, *commands):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        reader = sock.makefile("r", encoding="ascii", newline="\n")
        for cmd in commands:
            sock.sendall((cmd + "\n").encode("ascii"))
        return [line.rstrip("\n") for line in reader]


class NutServerTest(unittest.TestCase):
    def setUp(self):
        self.ups = mock.Mock()
        self.ups.nut_vars.return_value = {
            "device.mfr": "Argon Forty",
            "ups.status": "OL CHRG",
            "battery.charge": "72",
        }
        self.server = nut.NutServer(self.ups, host="127.0.0.1", port=0)
        self.server.start()
        self.addCleanup(self.server.stop)

    def test_protocol_responses(self):
        lines = send_commands(
            self.server.port,
            "VER",
            "NETVER",
            "USERNAME guest",
            "PASSWORD secret",
            "STARTTLS",
            "LIST UPS",
            "GET UPSDESC argon",
            "LIST VAR argon",
            "GET VAR argon battery.charge",
            "GET VAR argon missing.var",
            "LIST CMD argon",
            "LIST RW argon",
            "LIST VAR other",
            "BOGUS",
            "LOGOUT",
        )
        self.assertEqual(
            lines,
            [
                nut.VER,
                nut.NETVER,
                "OK",
                "OK",
                "ERR FEATURE-NOT-CONFIGURED",
                "BEGIN LIST UPS",
                'UPS argon "Argon Industria UPS"',
                "END LIST UPS",
                'UPSDESC argon "Argon Industria UPS"',
                "BEGIN LIST VAR argon",
                'VAR argon device.mfr "Argon Forty"',
                'VAR argon ups.status "OL CHRG"',
                'VAR argon battery.charge "72"',
                "END LIST VAR argon",
                'VAR argon battery.charge "72"',
                "ERR VAR-NOT-SUPPORTED",
                "BEGIN LIST CMD argon",
                "END LIST CMD argon",
                "BEGIN LIST RW argon",
                "END LIST RW argon",
                "ERR UNKNOWN-UPS",
                "ERR UNKNOWN-COMMAND",
                "OK Goodbye",
            ],
        )

    def test_driver_not_connected_when_ups_offline(self):
        self.ups.nut_vars.return_value = None
        lines = send_commands(
            self.server.port,
            "LIST VAR argon",
            "GET VAR argon battery.charge",
            "LOGOUT",
        )
        self.assertEqual(
            lines,
            [
                "ERR DRIVER-NOT-CONNECTED",
                "ERR DRIVER-NOT-CONNECTED",
                "OK Goodbye",
            ],
        )


if __name__ == "__main__":
    unittest.main()
