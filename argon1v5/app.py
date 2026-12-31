"""Ingress UI and API of the Argon ONE V5 app."""

import datetime
import json
import os
import signal
import socket
import sys

import firmware
import flasher
import nut
import oled
import ups
from flask import Flask, abort, jsonify, request
from waitress import serve

INGRESS_IP = "172.30.32.2"
PORT = 8099


def create_app(flash, display, ups_monitor=None, ingress_only=True):
    app = Flask(__name__, static_folder="static")
    app.config["MAX_CONTENT_LENGTH"] = firmware.MAX_UPLOAD

    @app.before_request
    def guard():
        if request.path == "/health":
            return
        # Other apps share the network and must not be able to erase the module
        # or send commands to the UPS.
        if ingress_only and request.remote_addr != INGRESS_IP:
            abort(403)
        # A cross-site form cannot set this header.
        if request.method == "POST" and request.headers.get("X-Requested-With") != "argon":
            abort(403)

    @app.get("/health")
    def health():
        return "ok"

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/status")
    def status():
        return jsonify(
            oled=display.state,
            oled_preview=display.preview(),
            ups=ups_monitor.snapshot() if ups_monitor is not None else None,
            nut_host=socket.gethostname(),
            nut_port=nut.PORT,
            nut_ups=nut.UPS_NAME,
            ports=flasher.ports(),
            job=flash.status(),
            catalogue=[{"key": k, "name": v["name"], "source": v["source"]}
                       for k, v in firmware.CATALOGUE.items()],
            files=flash.store.names())

    @app.post("/api/ups/sync-rtc")
    def ups_sync_rtc():
        if ups_monitor is None:
            return jsonify(error="UPS is not available"), 503
        try:
            ups_monitor.sync_rtc()
        except RuntimeError as err:
            return jsonify(error=str(err)), 503
        return jsonify(ok=True)

    @app.post("/api/ups/meter-reset")
    def ups_meter_reset():
        if ups_monitor is None:
            return jsonify(error="UPS is not available"), 503
        try:
            ups_monitor.reset_meter()
        except RuntimeError as err:
            return jsonify(error=str(err)), 503
        return jsonify(ok=True)

    @app.post("/api/ups/wake")
    def ups_wake():
        if ups_monitor is None:
            return jsonify(error="UPS is not available"), 503
        body = request.get_json(silent=True) or {}
        raw = body.get("wake_utc")
        if not isinstance(raw, str) or not raw:
            return jsonify(error="Missing wake_utc"), 400
        try:
            dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            dt_utc = dt.astimezone(datetime.timezone.utc)
            if not 2000 <= dt_utc.year <= 2099:
                raise ValueError("Year must be between 2000 and 2099")
        except ValueError as err:
            return jsonify(error=str(err)), 400
        try:
            ups_monitor.set_wake(dt_utc)
        except RuntimeError as err:
            return jsonify(error=str(err)), 503
        return jsonify(ok=True)

    @app.post("/api/upload")
    def upload():
        file = request.files.get("file")
        if not file:
            return jsonify(error="No file"), 400
        try:
            return jsonify(name=flash.store.add_upload(file.filename, file.read()))
        except firmware.FirmwareError as err:
            return jsonify(error=str(err)), 400

    @app.post("/api/job")
    def job():
        body = request.get_json()
        try:
            flash.start(body.get("action"), body.get("port"), body.get("firmware"),
                        body.get("backup", True) is not False)
        except flasher.Busy:
            return jsonify(error="Another job is running"), 409
        except ValueError as err:
            return jsonify(error=str(err)), 400
        return jsonify(ok=True)

    return app


def main():
    with open("/data/options.json", encoding="utf-8") as file:
        options = json.load(file)
    ups_monitor = ups.Ups(options)
    nut_server = nut.NutServer(ups_monitor) if options.get("ups") else None
    display = oled.Oled(options, ups=ups_monitor)
    flash = flasher.Flasher(firmware.Store("/data/firmware"))

    def stop(*_):
        display.stop()
        if nut_server is not None:
            nut_server.stop()
        ups_monitor.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    ups_monitor.start()
    if nut_server is not None:
        nut_server.start()
    display.start()
    print(f"Listening on :{PORT}", flush=True)
    serve(create_app(flash, display, ups_monitor, "ARGON_DEV" not in os.environ),
          host="0.0.0.0", port=PORT, threads=4)


if __name__ == "__main__":
    main()
