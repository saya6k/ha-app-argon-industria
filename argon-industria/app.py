"""Ingress UI and API of the Argon Industria app."""

import json
import os
import signal
import sys

import firmware
import flasher
import oled
from flask import Flask, abort, jsonify, request
from waitress import serve

INGRESS_IP = "172.30.32.2"
PORT = 8099


def create_app(flash, display, ingress_only=True):
    app = Flask(__name__, static_folder="static")
    app.config["MAX_CONTENT_LENGTH"] = firmware.MAX_UPLOAD

    @app.before_request
    def guard():
        if request.path == "/health":
            return
        # Other apps share the network and must not be able to erase the module.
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
            ports=flasher.ports(),
            job=flash.status(),
            catalogue=[{"key": k, "name": v["name"], "source": v["source"]}
                       for k, v in firmware.CATALOGUE.items()],
            files=flash.store.names())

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
    display = oled.Oled(options)
    flash = flasher.Flasher(firmware.Store("/data/firmware"))

    def stop(*_):
        display.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    display.start()
    print(f"Listening on :{PORT}", flush=True)
    serve(create_app(flash, display, "ARGON_DEV" not in os.environ),
          host="0.0.0.0", port=PORT, threads=4)


if __name__ == "__main__":
    main()
