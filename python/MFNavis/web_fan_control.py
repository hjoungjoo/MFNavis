"""Authenticated, same-origin interface to the restricted fan helper."""

import subprocess
from urllib.parse import urlsplit

from flask import jsonify, request, session

from PiFinder.fan_control import FanControl, validate_settings


def register_fan_control_routes(app, control=None):
    control = control or FanControl()

    @app.route("/tools/api/fan", methods=["GET", "POST"])
    def fan_control():
        if not session.get("authenticated"):
            return jsonify(error="Unauthorized"), 401
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if request.headers.get("X-MFNavis-Request") != "fan-settings" or (
                origin and urlsplit(origin).netloc != request.host
            ):
                return jsonify(error="Same-origin request required"), 403
            data = request.get_json(silent=True)
            if (
                not isinstance(data, dict)
                or set(data) != {"settings", "recalibrate"}
                or type(data["recalibrate"]) is not bool
            ):
                return jsonify(error="Invalid fan settings request"), 400
            try:
                state = control.apply(
                    validate_settings(data["settings"]), data["recalibrate"]
                )
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                return jsonify(error=str(exc)), 503
        else:
            state = control.snapshot()
        response = jsonify(state)
        response.headers["Cache-Control"] = "no-store"
        return response
