import io
import json
import logging
import math
import time
import uuid
import os
import argparse
import sys
import pwd
import multiprocessing
import threading
import sh
from datetime import datetime, timezone
from functools import wraps

import pydeepskylog as pds
from PIL import Image
from PiFinder import gps_time_sync, timez, indi_limits
from PiFinder import utils, calc_utils, config, location_catalog
from PiFinder.branding import PRODUCT_NAME
from PiFinder.db.observations_db import (
    ObservationsDatabase,
)
from PiFinder.equipment import (
    EYEPIECE_LIMITS,
    MOUNT_TYPES,
    NAME_MAX_LENGTH,
    TELESCOPE_LIMITS,
    Eyepiece,
    Telescope,
    format_measurement,
)
from PiFinder.indi_align import BRIGHT_ALIGN_STARS, clamp_align_points, get_align_star
from PiFinder.keyboard_interface import KeyboardInterface
from PiFinder.multiproclogging import MultiprocLogging
from PiFinder.livecam_config import SESSION_ONLY_KEYS, settings_from_config

from flask import (
    Flask,
    request,
    jsonify,
    send_file,
    redirect,
    session,
    make_response,
)
from urllib.parse import quote, urlsplit
from flask_babel import Babel, gettext  # type: ignore[import-untyped]
from werkzeug.routing import IntegerConverter
from waitress import serve as waitress_serve

from PiFinder import i18n  # noqa: F401

_ = gettext


def parse_coordinate(value, field_name):
    """Parse a coordinate/measurement field, accepting comma or period decimals."""
    if value is None:
        raise ValueError(_("%s is required") % field_name)
    try:
        return float(str(value).strip().replace(",", "."))
    except ValueError:
        raise ValueError(_("%s must be a number") % field_name)


# Custom converter to handle negative integers in Flask routes
class SignedIntConverter(IntegerConverter):
    regex = r"-?\d+"


sys_utils = utils.get_sys_utils()

logger = logging.getLogger("Server")
logs_logger = logging.getLogger("Server.Logs")

# Generate a secret to validate the auth cookie
SESSION_SECRET = str(uuid.uuid4())
WEB_MOTION_LEASE_SECONDS = 1.2
WEB_MOTION_KEEPALIVE_INTERVAL = 0.4
WEB_BACKLASH_MIN_VALUE = 0
WEB_BACKLASH_MAX_VALUE = 3600
WEB_BACKLASH_DEFAULT_REPEATS = 10
WEB_BACKLASH_MIN_REPEATS = 1
WEB_BACKLASH_MAX_REPEATS = 50
WEB_BACKLASH_STOP_REQUEST_FILE = utils.runtime_dir / "mount_control_stop_request.json"
WEB_POINTING_RESET_REQUEST_FILE = utils.runtime_dir / "pointing_reset_request.json"
DEFAULT_WEB_LANGUAGE = "en"


# Bounds for the location fields the GPS form writes.  The /locations
# handlers enforce the same ranges inline.
LATITUDE_LIMITS = (-90.0, 90.0)
LONGITUDE_LIMITS = (-180.0, 180.0)
ALTITUDE_LIMITS = (-1000.0, 10000.0)


def parse_measurement(value, field_name, limits, default=None):
    """Parse a numeric field and range-check it against ``limits``.

    ``limits`` is any (minimum, maximum) pair — an equipment ``Limits``
    or one of the location tuples above.  A blank field falls back to
    ``default`` when one is given, and is an error otherwise: a value the
    user left empty must not silently become zero.
    """
    if default is not None and (value is None or str(value).strip() == ""):
        return default

    number = parse_coordinate(value, field_name)
    minimum, maximum = limits
    if not minimum <= number <= maximum:
        raise ValueError(
            _("%(field)s must be between %(minimum)s and %(maximum)s")
            % {
                "field": field_name,
                "minimum": format_measurement(minimum),
                "maximum": format_measurement(maximum),
            }
        )
    return number


def parse_name(value, field_name, required=True):
    """Parse and length-check a free-text field, returning it stripped."""
    text = (value or "").strip()
    if required and not text:
        raise ValueError(_("%s is required") % field_name)
    if len(text) > NAME_MAX_LENGTH:
        raise ValueError(
            _("%(field)s must be %(maximum)s characters or fewer")
            % {"field": field_name, "maximum": NAME_MAX_LENGTH}
        )
    return text


def check_equipment_limits(record, limits):
    """Re-check an equipment record's measurements against ``limits``.

    For records that never pass through the edit form — the DeepskyLog
    import — so an upstream value out of range is caught before it is
    written into config rather than at the next boot.
    """
    for field, limit in limits.items():
        parse_measurement(getattr(record, field), field, limit)
    if not record.name.strip():
        raise ValueError(_("%s is required") % _("Name"))


def submitted_eyepiece(form):
    """The raw submitted eyepiece values, keyed as the edit template reads
    them, so a rejected form comes back with what the user typed still in it.
    """
    return {
        "make": form.get("make", ""),
        "name": form.get("name", ""),
        "focal_length_mm": form.get("focal_length_mm", ""),
        "afov": form.get("afov", ""),
        "field_stop": form.get("field_stop", ""),
    }


def submitted_telescope(form):
    """The raw submitted instrument values, keyed as the edit template reads
    them, so a rejected form comes back with what the user typed still in it.
    """
    return {
        "make": form.get("make", ""),
        "name": form.get("name", ""),
        "aperture_mm": form.get("aperture", ""),
        "focal_length_mm": form.get("focal_length_mm", ""),
        "obstruction_perc": form.get("obstruction_perc", ""),
        "mount_type": form.get("mount_type", ""),
        "flip_image": bool(form.get("flip")),
        "flop_image": bool(form.get("flop")),
        "reverse_arrow_a": bool(form.get("reverse_arrow_a")),
        "reverse_arrow_b": bool(form.get("reverse_arrow_b")),
    }


def eyepiece_from_form(form) -> Eyepiece:
    """Build an Eyepiece from submitted form values.

    Raises ValueError — with a message meant for the user — if any field
    is missing, unparseable or out of range.
    """
    return Eyepiece(
        make=parse_name(form.get("make"), _("Make"), required=False),
        name=parse_name(form.get("name"), _("Name")),
        focal_length_mm=parse_measurement(
            form.get("focal_length_mm"),
            _("Focal length"),
            EYEPIECE_LIMITS["focal_length_mm"],
        ),
        afov=parse_measurement(
            form.get("afov"), _("Apparent field of view"), EYEPIECE_LIMITS["afov"]
        ),
        field_stop=parse_measurement(
            form.get("field_stop"),
            _("Field stop"),
            EYEPIECE_LIMITS["field_stop"],
            default=0.0,
        ),
    )


def replace_telescope(equipment, index: int, telescope: Telescope) -> None:
    """Overwrite the telescope at ``index`` with an edited record.

    The edit form has no alignment field, so the record it builds has no
    alignment point; carry the existing one over, or saving an edit would
    silently un-align the telescope.  Raises IndexError for a bad index.
    """
    telescope.target_pixel = equipment.telescopes[index].target_pixel
    equipment.telescopes[index] = telescope


def telescope_from_form(form) -> Telescope:
    """Build a Telescope from submitted form values.

    Raises ValueError — with a message meant for the user — if any field
    is missing, unparseable or out of range.
    """
    mount_type = (form.get("mount_type") or MOUNT_TYPES[0]).strip().lower()
    if mount_type not in MOUNT_TYPES:
        raise ValueError(_("%s is not a valid mount type") % mount_type)

    return Telescope(
        make=parse_name(form.get("make"), _("Make"), required=False),
        name=parse_name(form.get("name"), _("Instrument name")),
        aperture_mm=parse_measurement(
            form.get("aperture"), _("Aperture"), TELESCOPE_LIMITS["aperture_mm"]
        ),
        focal_length_mm=parse_measurement(
            form.get("focal_length_mm"),
            _("Focal length"),
            TELESCOPE_LIMITS["focal_length_mm"],
        ),
        obstruction_perc=parse_measurement(
            form.get("obstruction_perc"),
            _("Obstruction"),
            TELESCOPE_LIMITS["obstruction_perc"],
            default=0.0,
        ),
        mount_type=mount_type,
        flip_image=bool(form.get("flip")),
        flop_image=bool(form.get("flop")),
        reverse_arrow_a=bool(form.get("reverse_arrow_a")),
        reverse_arrow_b=bool(form.get("reverse_arrow_b")),
    )


def auth_required(func):
    def auth_wrapper(*args, **kwargs):
        # check for and validate session
        if "authenticated" in session and session["authenticated"]:
            return func(*args, **kwargs)

        # Pass the original URL via ?next= so Safari preserves it across redirects
        return redirect(f"/login?next={quote(request.url, safe='')}")

    auth_wrapper.__name__ = func.__name__
    return auth_wrapper


class MockSharedState:
    """Mock shared state for standalone testing"""

    def __init__(self):
        self._location = type(
            "Location", (), {"lock": False, "lat": None, "lon": None, "altitude": None}
        )()
        self._screen_img = None
        self._solve_state = False
        self._solution = None
        self._raw_live_frame = None
        self._livecam_settings = {}

    def location(self):
        return self._location

    def screen(self):
        return self._screen_img

    def solve_state(self):
        return self._solve_state

    def solution(self):
        return self._solution

    def raw_live_frame(self):
        return self._raw_live_frame

    def set_raw_live_frame(self, value):
        self._raw_live_frame = value

    def livecam_settings(self):
        return dict(self._livecam_settings)

    def set_livecam_settings(self, value):
        self._livecam_settings = dict(value or {})


def server_locale():
    language = request.cookies.get("mfnavis_web_language", DEFAULT_WEB_LANGUAGE)
    return language if language in {"en", "ko"} else DEFAULT_WEB_LANGUAGE


class Server:
    def __init__(
        self,
        keyboard_queue=None,
        ui_queue=None,
        gps_queue=None,
        mountcontrol_queue=None,
        shared_state=None,
        is_debug=False,
        goto_guide_queue=None,
        camera_command_queue=None,
    ):
        self.version_txt = f"{utils.pifinder_dir}/version.txt"
        # The installed service runs as the chosen OS account, which need not
        # be named "pifinder". PAM and passwd must target that same account.
        self.login_user = pwd.getpwuid(os.geteuid()).pw_name
        self.keyboard_queue = keyboard_queue or multiprocessing.Queue()
        self.ui_queue = ui_queue or multiprocessing.Queue()
        self.gps_queue = gps_queue or multiprocessing.Queue()
        self.mountcontrol_queue = mountcontrol_queue
        self.goto_guide_queue = goto_guide_queue
        # Camera process command queue (set_exp:/set_gain:). None when the web
        # server runs standalone, in which case the camera controls report
        # themselves as unavailable instead of dropping commands.
        self.camera_command_queue = camera_command_queue
        self.shared_state = shared_state or MockSharedState()
        if hasattr(self.shared_state, "set_livecam_settings"):
            self.shared_state.set_livecam_settings(
                settings_from_config(config.Config())
            )
        self.ki = KeyboardInterface()
        # gps info
        self.lat = None
        self.lon = None
        self.altitude = None
        self.gps_locked = False
        # Location/time sync uses PyIndi and can wait for a slow mount or a
        # missing property.  Never let that wait consume a Waitress worker.
        self._indi_location_time_sync_lock = threading.Lock()
        self._indi_location_time_sync_status = {
            "state": "idle",
            "message": "",
            "updated_at": None,
        }
        # Property reads are used by page rendering and the live-value poll.
        # Keep them out of Waitress workers as well; a stalled indiserver must
        # not make the entire web UI unavailable.
        self._indi_properties_lock = threading.Lock()
        self._indi_properties_cache = {}
        self._indi_properties_refresh_running = False

        self.button_dict = {
            "PLUS": self.ki.PLUS,
            "MINUS": self.ki.MINUS,
            "SQUARE": self.ki.SQUARE,
            "LEFT": self.ki.LEFT,
            "UP": self.ki.UP,
            "DOWN": self.ki.DOWN,
            "RIGHT": self.ki.RIGHT,
            "ALT_PLUS": self.ki.ALT_PLUS,
            "ALT_MINUS": self.ki.ALT_MINUS,
            "ALT_LEFT": self.ki.ALT_LEFT,
            "ALT_UP": self.ki.ALT_UP,
            "ALT_DOWN": self.ki.ALT_DOWN,
            "ALT_RIGHT": self.ki.ALT_RIGHT,
            "ALT_0": self.ki.ALT_0,
            "ALT_SQUARE": self.ki.ALT_SQUARE,
            "LNG_LEFT": self.ki.LNG_LEFT,
            "LNG_UP": self.ki.LNG_UP,
            "LNG_DOWN": self.ki.LNG_DOWN,
            "LNG_RIGHT": self.ki.LNG_RIGHT,
            "LNG_SQUARE": self.ki.LNG_SQUARE,
        }

        self.network = sys_utils.Network()

        # Initialize Flask app with absolute template path
        views2_path = os.path.join(os.path.dirname(__file__), "..", "views")
        views2_path = os.path.abspath(views2_path)
        logger.debug(f"Template folder path: {views2_path}")

        app = Flask(__name__, template_folder=views2_path)

        @app.errorhandler(sh.ErrorReturnCode)
        @app.errorhandler(PermissionError)
        def system_command_failed(error):
            # Privileged command output can include credentials.
            logger.error("Device operation failed: %s", type(error).__name__)
            return _("Device operation failed. Check service permissions."), 503

        app.secret_key = SESSION_SECRET
        app.config["BABEL_DEFAULT_LOCALE"] = DEFAULT_WEB_LANGUAGE
        app.config["BABEL_TRANSLATION_DIRECTORIES"] = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "locale")
        )

        @app.before_request
        def observe_web_session():
            if session.get("authenticated") and request.endpoint != "static":
                from PiFinder.power import notify

                notify(self.shared_state, "remote")

        @app.after_request
        def vary_web_language(response):
            if response.mimetype == "text/html":
                response.vary.add("Cookie")
            return response

        # Register the custom signed integer converter
        app.url_map.converters["signed_int"] = SignedIntConverter

        logger.info(f"Flask app created successfully: {app}")
        logger.info(f"Template folder: {app.template_folder}")

        # Setup Babel for i18n
        Babel(app, locale_selector=server_locale)  # Picked up by app variable

        # Configure Jinja2 environment for i18n
        app.jinja_env.add_extension("jinja2.ext.i18n")

        app.jinja_env.globals["_"] = gettext
        app.jinja_env.globals["web_language"] = server_locale
        from PiFinder.web_i18n import catalog_description, web_messages

        app.jinja_env.globals["web_messages"] = web_messages
        app.jinja_env.globals["catalog_description"] = catalog_description

        # Equipment measurements are floats; render 1000.0 as "1000" so the
        # tables and edit forms read the way the user typed them.
        app.jinja_env.filters["measurement"] = format_measurement
        app.jinja_env.globals["name_max_length"] = NAME_MAX_LENGTH

        # # Create a simple gettext function for templates that works without translation files
        # def simple_gettext(text):
        #     return text

        # def simple_ngettext(singular, plural, n):
        #     return singular if n == 1 else plural

        # app.jinja_env.install_gettext_callables(simple_gettext, simple_ngettext, newstyle=True)

        # # Create a context-safe translation function
        # def translate(text):
        #     try:
        #         from flask_babel import gettext
        #         return gettext(text)
        #     except Exception:
        #         return text

        # # Make translation function available to routes
        # app.jinja_env.globals['_'] = translate

        # Customer-accessible local license documents, confined to notice roots.
        @app.route("/legal/<path:filename>")
        def product_legal(filename):
            from flask import abort, send_from_directory

            repo = os.path.dirname(os.path.dirname(views2_path))
            if filename in {
                "THIRD_PARTY_NOTICES.md",
                "THIRD_PARTY_NOTICES_ko.md",
                "docs/MFNAVIS_RELEASE_en.md",
                "docs/MFNAVIS_RELEASE_ko.md",
                "python/views/css/mfnavis-korean.LICENSE.txt",
                "deployment/imx678/README.md",
            }:
                return send_from_directory(repo, filename, mimetype="text/plain")
            for prefix in ("LICENSES/", "OPEN_SOURCE_LICENSES/"):
                if filename.startswith(prefix):
                    return send_from_directory(
                        os.path.join(repo, prefix),
                        filename[len(prefix) :],
                        mimetype="text/plain",
                    )
            abort(404)

        # Offline manuals are public, with only the two published editions exposed.
        @app.route("/manual/<path:filename>")
        def product_manual(filename):
            from flask import abort, send_from_directory

            if filename not in {
                "user_manual_ko.html",
                "user_manual_en.html",
                "user_manual_ko.pdf",
                "user_manual_en.pdf",
            }:
                abort(404)
            repo = os.path.dirname(os.path.dirname(views2_path))
            return send_from_directory(os.path.join(repo, "docs", "manual"), filename)

        # Static files routes
        @app.route("/images/<path:filename>")
        def send_image(filename):
            return send_file(
                os.path.join(views2_path, "images", filename),
                mimetype="image/svg+xml" if filename.endswith(".svg") else "image/png",
            )

        @app.route("/js/<path:filename>")
        def send_js(filename):
            return send_file(os.path.join(views2_path, "js", filename))

        @app.route("/css/<path:filename>")
        def send_css(filename):
            return send_file(os.path.join(views2_path, "css", filename))

        @app.route("/manifest.webmanifest")
        def send_manifest():
            return send_file(
                os.path.join(views2_path, "manifest.webmanifest"),
                mimetype="application/manifest+json",
            )

        @app.route("/service-worker.js")
        def send_service_worker():
            response = send_file(
                os.path.join(views2_path, "service-worker.js"),
                mimetype="text/javascript",
            )
            response.headers["Service-Worker-Allowed"] = "/"
            return response

        @app.route("/")
        def home():
            # logger.debug("/ called")
            # Get version info
            software_version = "Unknown"
            try:
                with open(self.version_txt, "r") as ver_f:
                    software_version = ver_f.read()
            except (FileNotFoundError, IOError) as e:
                logger.warning(f"Could not read version file: {str(e)}")

            # Try to update GPS state
            try:
                self.update_gps()
            except Exception as e:
                logger.error(f"Failed to update GPS in home route: {str(e)}")

            # Use GPS data if available
            lat_text = str(self.lat) if self.gps_locked else ""
            lon_text = str(self.lon) if self.gps_locked else ""
            gps_icon = "gps_fixed" if self.gps_locked else "gps_off"
            gps_text = gettext("Locked") if self.gps_locked else gettext("Not Locked")

            # Default camera values
            ra_text = "0"
            dec_text = "0"
            camera_icon = "broken_image"

            # Try to get solution data
            try:
                if self.shared_state.solve_state() is True:
                    camera_icon = "camera_alt"
                    solution = self.shared_state.solution()
                    if solution and solution.has_pointing():
                        aligned = solution.pointing.aligned.estimate
                        hh, mm, _ = calc_utils.ra_to_hms(aligned.RA)
                        ra_text = f"{hh:02.0f}h{mm:02.0f}m"
                        dec_text = f"{aligned.Dec: .2f}"
            except Exception as e:
                logger.error(f"Failed to get solution data: {str(e)}")

            # Render the template with available data
            return app.jinja_env.get_template("index.html").render(
                title=gettext("Home"),
                software_version=software_version,
                wifi_mode=self.network.wifi_mode(),
                ip=self.network.local_ip(),
                network_name=self.network.get_connected_ssid(),
                gps_icon=gps_icon,
                gps_text=gps_text,
                lat_text=lat_text,
                lon_text=lon_text,
                camera_icon=camera_icon,
                ra_text=ra_text,
                dec_text=dec_text,
            )

        @app.route("/login", methods=["GET", "POST"])
        def login():
            if request.method == "POST":
                password = request.form.get("password")
                # Read from hidden form field (set by GET handler); fall back to session
                origin_url = request.form.get("origin_url") or session.get(
                    "origin_url", "/"
                )
                if sys_utils.verify_password(self.login_user, password):
                    session["authenticated"] = True
                    session.pop("origin_url", None)
                    return redirect(origin_url)
                else:
                    return app.jinja_env.get_template("login.html").render(
                        title=gettext("Login"),
                        origin_url=origin_url,
                        error_message=gettext("Invalid Password"),
                    )
            else:
                # Prefer ?next= URL param (set by auth_required); fall back to session
                origin_url = request.args.get("next", session.get("origin_url", "/"))
                return app.jinja_env.get_template("login.html").render(
                    title=gettext("Login"), origin_url=origin_url
                )

        @app.route("/remote")
        @auth_required
        def remote():
            return app.jinja_env.get_template("remote.html").render(title=_("Remote"))

        @app.route("/advanced")
        @auth_required
        def advanced():
            return app.jinja_env.get_template("advanced.html").render(
                title=_("Advanced")
            )

        @app.route("/network")
        @auth_required
        def network_page():
            show_new_form = request.args.get("add_new", 0)
            scanned_networks = []
            scan_error = ""
            if show_new_form:
                try:
                    scanned_networks = self.network.scan_wifi_networks()
                except Exception as e:
                    logger.warning("Wi-Fi scan failed: %s", e)
                    scan_error = _("Wi-Fi scan failed")

            return app.jinja_env.get_template("network.html").render(
                title=_("Network"),
                net=self.network,
                show_new_form=show_new_form,
                scanned_networks=scanned_networks,
                scan_error=scan_error,
            )

        @app.route("/gps")
        @auth_required
        def gps_page():
            self.update_gps()
            show_new_form = request.args.get("add_new", 0)
            logger.debug(
                "/gps: %f, %f, %f ",
                self.lat or 0.0,
                self.lon or 0.0,
                self.altitude or 0.0,
            )

            return app.jinja_env.get_template("gps.html").render(
                title=_("GPS"),
                show_new_form=show_new_form,
                lat=self.lat,
                lon=self.lon,
                altitude=self.altitude,
            )

        @app.route("/gps/update", methods=["POST"])
        @auth_required
        def gps_update():
            lat = request.form.get("latitudeDecimal")
            lon = request.form.get("longitudeDecimal")
            altitude = request.form.get("altitude")
            date_req = request.form.get("date")
            time_req = request.form.get("time")

            try:
                latitude = parse_measurement(lat, _("Latitude"), LATITUDE_LIMITS)
                longitude = parse_measurement(lon, _("Longitude"), LONGITUDE_LIMITS)
                height = parse_measurement(altitude, _("Altitude"), ALTITUDE_LIMITS)
                datetime_utc = None
                if time_req and date_req:
                    try:
                        datetime_obj = timez.parse(
                            f"{date_req} {time_req}", "%Y-%m-%d %H:%M:%S"
                        )
                    except ValueError:
                        raise ValueError(_("Date and time must be YYYY-MM-DD h:m:s"))
                    datetime_utc = datetime_obj.replace(tzinfo=timezone.utc)
            except ValueError as e:
                # Re-render with what was typed, the way /locations does.
                return app.jinja_env.get_template("gps.html").render(
                    title=_("GPS"),
                    show_new_form=0,
                    lat=lat,
                    lon=lon,
                    altitude=altitude,
                    error_message=str(e),
                )

            gps_lock(latitude, longitude, height)
            if datetime_utc is not None:
                time_lock(datetime_utc)
            logger.debug(
                "GPS update: %s, %s, %s, %s, %s", lat, lon, altitude, date_req, time_req
            )
            time.sleep(1)  # give the gps thread a chance to update
            return redirect("/")

        @app.route("/locations")
        @auth_required
        def locations_page():
            show_new_form = request.args.get("add_new", 0)
            cfg = config.Config()
            cfg.load_config()  # Ensure config is loaded
            return app.jinja_env.get_template("locations.html").render(
                title=_("Locations"),
                locations=cfg.locations.locations,
                show_new_form=show_new_form,
            )

        @app.route("/locations/catalog/countries")
        @auth_required
        def locations_catalog_countries():
            return jsonify({"countries": location_catalog.countries()})

        @app.route("/locations/catalog/regions")
        @auth_required
        def locations_catalog_regions():
            country = request.args.get("country", "")
            return jsonify({"regions": location_catalog.regions(country)})

        @app.route("/locations/catalog/districts")
        @auth_required
        def locations_catalog_districts():
            country = request.args.get("country", "")
            region = request.args.get("region", "")
            return jsonify({"districts": location_catalog.districts(country, region)})

        @app.route("/locations/catalog/places")
        @auth_required
        def locations_catalog_places():
            country = request.args.get("country", "")
            region = request.args.get("region", "")
            district = request.args.get("district", "")
            return jsonify(
                {"places": location_catalog.places(country, region, district)}
            )

        @app.route("/locations/add", methods=["POST"])
        @auth_required
        def location_add():
            try:
                logger.info(
                    "Location add request: name=%r lat=%r lon=%r altitude=%r error=%r source=%r",
                    request.form.get("name"),
                    request.form.get("latitude"),
                    request.form.get("longitude"),
                    request.form.get("altitude"),
                    request.form.get("error_in_m"),
                    request.form.get("source"),
                )
                name = (request.form.get("name") or "").strip()
                lat = parse_coordinate(request.form.get("latitude"), _("Latitude"))
                lon = parse_coordinate(request.form.get("longitude"), _("Longitude"))
                altitude = parse_coordinate(request.form.get("altitude"), _("Altitude"))
                error_in_m = parse_coordinate(
                    request.form.get("error_in_m", "0"), _("Error")
                )
                source = request.form.get("source", "Manual Entry")

                # Server-side validation
                if not name:
                    raise ValueError(_("Location name is required"))
                if not (-90 <= lat <= 90):
                    raise ValueError(_("Latitude must be between -90 and 90"))
                if not (-180 <= lon <= 180):
                    raise ValueError(_("Longitude must be between -180 and 180"))
                if not (-1000 <= altitude <= 10000):
                    raise ValueError(
                        _("Altitude must be between -1000 and 10000 meters")
                    )
                if not (0 <= error_in_m <= 10000):
                    raise ValueError(_("Error must be between 0 and 10000 meters"))

                from PiFinder.locations import Location

                new_location = Location(
                    name=name,
                    latitude=lat,
                    longitude=lon,
                    height=altitude,
                    error_in_m=error_in_m,
                    source=source,
                )

                cfg = config.Config()
                cfg.load_config()
                cfg.locations.add_location(new_location)
                cfg.save_locations()

                self.ui_queue.put("reload_config")
                return redirect("/locations")

            except ValueError as e:
                logger.warning("Location add failed validation: %s", e)
                return app.jinja_env.get_template("locations.html").render(
                    title=_("Locations"),
                    locations=config.Config().locations.locations,
                    show_new_form=1,
                    error_message=str(e),
                )

        @app.route("/locations/rename/<int:location_id>", methods=["POST"])
        @auth_required
        def location_rename(location_id):
            try:
                cfg = config.Config()
                cfg.load_config()

                if not (0 <= location_id < len(cfg.locations.locations)):
                    raise ValueError("Invalid location ID")

                name = (request.form.get("name") or "").strip()
                lat = parse_coordinate(request.form.get("latitude"), _("Latitude"))
                lon = parse_coordinate(request.form.get("longitude"), _("Longitude"))
                altitude = parse_coordinate(request.form.get("altitude"), _("Altitude"))
                error_in_m = parse_coordinate(
                    request.form.get("error_in_m", "0"), _("Error")
                )
                source = request.form.get("source", "Manual Entry")

                # Server-side validation
                if not name:
                    raise ValueError(_("Location name is required"))
                if not (-90 <= lat <= 90):
                    raise ValueError(_("Latitude must be between -90 and 90"))
                if not (-180 <= lon <= 180):
                    raise ValueError(_("Longitude must be between -180 and 180"))
                if not (-1000 <= altitude <= 10000):
                    raise ValueError(
                        _("Altitude must be between -1000 and 10000 meters")
                    )
                if not (0 <= error_in_m <= 10000):
                    raise ValueError(_("Error must be between 0 and 10000 meters"))

                location = cfg.locations.locations[location_id]
                location.name = name
                location.latitude = lat
                location.longitude = lon
                location.height = altitude
                location.error_in_m = error_in_m
                location.source = source

                cfg.save_locations()
                self.ui_queue.put("reload_config")
                return redirect("/locations")

            except ValueError as e:
                return app.jinja_env.get_template("locations.html").render(
                    title=_("Locations"),
                    locations=config.Config().locations.locations,
                    show_new_form=0,
                    error_message=str(e),
                )

        @app.route("/locations/delete/<int:location_id>")
        @auth_required
        def location_delete(location_id):
            cfg = config.Config()
            cfg.load_config()
            if 0 <= location_id < len(cfg.locations.locations):
                location = cfg.locations.locations[location_id]
                cfg.locations.remove_location(location)
                cfg.save_locations()
                # Notify main process to reload config
                self.ui_queue.put("reload_config")
            return redirect("/locations")

        @app.route("/locations/set_default/<int:location_id>")
        @auth_required
        def location_set_default(location_id):
            cfg = config.Config()
            cfg.load_config()
            if 0 <= location_id < len(cfg.locations.locations):
                location = cfg.locations.locations[location_id]
                cfg.locations.set_default(location)
                cfg.save_locations()
                # Notify main process to reload config
                self.ui_queue.put("reload_config")
                # A deliberate default-site change should take effect now,
                # not wait for the GPS movement debounce.
                gps_lock(location.latitude, location.longitude, location.height)
                if self.mountcontrol_queue is not None:
                    self.mountcontrol_queue.put(
                        {
                            "type": "sync_location_time",
                            "latitude": location.latitude,
                            "longitude": location.longitude,
                            "elevation": location.height,
                        }
                    )
            return redirect("/locations")

        @app.route("/locations/load/<int:location_id>")
        @auth_required
        def location_load(location_id):
            cfg = config.Config()
            cfg.load_config()  # Ensure config is loaded
            if 0 <= location_id < len(cfg.locations.locations):
                location = cfg.locations.locations[location_id]
                gps_lock(location.latitude, location.longitude, location.height)
                if self.mountcontrol_queue is not None:
                    self.mountcontrol_queue.put(
                        {
                            "type": "sync_location_time",
                            "latitude": location.latitude,
                            "longitude": location.longitude,
                            "elevation": location.height,
                        }
                    )
            return redirect("/locations")

        # Waitress can handle multiple edits at once. Keep each file update
        # and its NetworkManager writes in the same order.
        network_settings_lock = threading.Lock()

        def network_edit(func):
            @wraps(func)
            def edit(*args, **kwargs):
                with network_settings_lock:
                    return func(*args, **kwargs)

            return edit

        @app.route("/network/add", methods=["POST"])
        @auth_required
        @network_edit
        def network_add():
            ssid = (request.form.get("ssid") or "").strip()
            scanned_ssid = (request.form.get("ssid_select") or "").strip()
            if not ssid and scanned_ssid != "__manual__":
                ssid = scanned_ssid
            psk = (request.form.get("psk") or "").strip()
            key_mgmt = "WPA-PSK" if psk else "NONE"

            try:
                self.network.add_wifi_network(ssid, key_mgmt, psk)
                return redirect("/network")
            except ValueError as e:
                return app.jinja_env.get_template("network.html").render(
                    title=_("Network"),
                    net=self.network,
                    show_new_form=1,
                    scanned_networks=self.network.scan_wifi_networks(),
                    scan_error="",
                    error_message=str(e),
                )

        @app.route("/network/delete/<int:network_id>")
        @auth_required
        @network_edit
        def network_delete(network_id):
            self.network.delete_wifi_network(network_id)
            return redirect("/network")

        @app.route("/network/move/<int:network_id>/<direction>")
        @auth_required
        @network_edit
        def network_move(network_id, direction):
            if direction in ("up", "down"):
                try:
                    self.network.move_wifi_network(network_id, direction)
                except OSError:
                    return _render_network_page(
                        error_message=_("Could not save the Wi-Fi priority changes.")
                    ), 503
            return redirect("/network")

        @app.route("/network/apply_sta", methods=["POST"])
        @auth_required
        @network_edit
        def network_apply_sta():
            try:
                self.network.apply_sta_changes()
                message = _("STA changes applied")
            except Exception as e:
                logger.warning("Could not apply STA changes: %s", type(e).__name__)
                return _render_network_page(
                    error_message=_("Could not apply the saved Wi-Fi settings.")
                ), 503
            return _render_network_page(status_message=message)

        @app.route("/network/connect/<int:network_id>", methods=["POST"])
        @auth_required
        def network_connect(network_id):
            ok, message = self.network.connect_wifi_network(network_id)
            if ok:
                return _render_network_page(status_message=message)
            return _render_network_page(error_message=message)

        def _render_network_page(status_message=None, error_message=None):
            return app.jinja_env.get_template("network.html").render(
                title=_("Network"),
                net=self.network,
                show_new_form=0,
                scanned_networks=[],
                scan_error="",
                status_message=status_message,
                error_message=error_message,
            )

        @app.route("/network/update", methods=["POST"])
        @auth_required
        @network_edit
        def network_update():
            wifi_mode = request.form.get("wifi_mode")
            ap_name = request.form.get("ap_name")
            ap_ip = request.form.get("ap_ip")
            ap_security = request.form.get("ap_security")
            ap_password = request.form.get("ap_password")
            apsta_share_internet = request.form.get("apsta_share_internet") == "1"
            sta_band_preference = request.form.get("sta_band_preference")
            host_name = request.form.get("host_name")
            # "1" = save AND apply (switch mode + restart); anything else saves
            # config files only, so the current session survives the edit.
            apply_now = request.form.get("apply") == "1"

            try:
                self.network.set_ap_name(ap_name)
                self.network.set_ap_ip(ap_ip)
                self.network.set_ap_security(ap_security, ap_password)
                self.network.set_apsta_internet_sharing(apsta_share_internet)
                self.network.set_sta_band_preference(sta_band_preference)
                self.network.set_host_name(host_name)
                if apply_now:
                    self.network.save_wifi_priorities(create_missing=True)
                    self.network.set_wifi_mode(wifi_mode)
                    return app.jinja_env.get_template("restart.html").render(
                        title=_("Restart")
                    )
                return _render_network_page(
                    status_message=_(
                        "Settings saved. Use Apply & Restart to activate them."
                    )
                )
            except ValueError as e:
                return _render_network_page(error_message=str(e))
            except (sh.ErrorReturnCode, OSError) as e:
                # Command output may contain network credentials. Keep it out
                # of both the response and the application log.
                logger.error(
                    "Network settings could not be applied: %s", type(e).__name__
                )
                return _render_network_page(
                    error_message=_(
                        "Could not save or apply network settings. Check the "
                        "MFNavis network permissions and system configuration. "
                        "Some settings may have been saved; no restart was requested."
                    )
                ), 503

        @app.route("/tools/pwchange", methods=["POST"])
        @auth_required
        def password_change():
            current_password = request.form.get("current_password")
            new_passworda = request.form.get("new_passworda")
            new_passwordb = request.form.get("new_passwordb")

            if new_passworda == "" or current_password == "" or new_passwordb == "":
                return app.jinja_env.get_template("tools.html").render(
                    title=_("Tools"),
                    error_message=_("You must fill in all password fields"),
                )

            if new_passworda == new_passwordb:
                if sys_utils.change_password(
                    self.login_user, current_password, new_passworda
                ):
                    return app.jinja_env.get_template("tools.html").render(
                        title=_("Tools"), status_message=_("Password Changed")
                    )
                else:
                    return app.jinja_env.get_template("tools.html").render(
                        title=_("Tools"), error_message=_("Incorrect current password")
                    )
            else:
                return app.jinja_env.get_template("tools.html").render(
                    title=_("Tools"), error_message=_("New passwords do not match")
                )

        @app.route("/system/restart")
        @auth_required
        def system_restart():
            """
            Restarts the RPI system
            """
            sys_utils.restart_system()
            return "restarting"

        @app.route("/system/restart_pifinder")
        @auth_required
        def pifinder_restart():
            """
            Restarts just the MFNavis software
            """
            if not sys_utils.restart_pifinder():
                return _("Restart failed"), 503
            return "restarting"

        @app.route("/equipment")
        @auth_required
        def equipment():
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"), equipment=config.Config().equipment
            )

        def equipment_page_error(message):
            """Render the equipment page with an error instead of raising.

            A hand-edited or stale URL carrying an index nobody owns used
            to reach the list and raise IndexError as a 500.
            """
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                error_message=message,
            )

        @app.route("/equipment/set_active_instrument/<int:instrument_id>")
        @auth_required
        def set_active_instrument(instrument_id: int):
            cfg = config.Config()
            if not 0 <= instrument_id < len(cfg.equipment.telescopes):
                return equipment_page_error(_("No such instrument"))
            cfg.equipment.set_active_telescope(cfg.equipment.telescopes[instrument_id])
            cfg.save_equipment()
            self.ui_queue.put("reload_config")
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=cfg.equipment,
                success_message=cfg.equipment.active_telescope.make
                + " "
                + cfg.equipment.active_telescope.name
                + " "
                + _("set as active instrument."),
            )

        @app.route("/equipment/set_active_eyepiece/<int:eyepiece_id>")
        @auth_required
        def set_active_eyepiece(eyepiece_id: int):
            cfg = config.Config()
            if not 0 <= eyepiece_id < len(cfg.equipment.eyepieces):
                return equipment_page_error(_("No such eyepiece"))
            cfg.equipment.set_active_eyepiece(cfg.equipment.eyepieces[eyepiece_id])
            cfg.save_equipment()
            self.ui_queue.put("reload_config")
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=cfg.equipment,
                success_message=cfg.equipment.active_eyepiece.make
                + " "
                + cfg.equipment.active_eyepiece.name
                + " "
                + _("set as active eyepiece."),
            )

        @app.route("/equipment/import_from_deepskylog", methods=["POST"])
        @auth_required
        def equipment_import():
            username = request.form.get("dsl_name")
            cfg = config.Config()
            skipped = 0
            if username:
                instruments = pds.dsl_instruments(username)
                for instrument in instruments:
                    if instrument["type"] == 0:
                        # Skip the naked eye
                        continue

                    try:
                        make = instrument["instrument_make"]["name"]

                        obstruction_perc = instrument["obstruction_perc"]
                        if obstruction_perc is None:
                            obstruction_perc = 0

                        # Convert the html special characters (ampersand, quote, ...) in instrument["name"]
                        # to the corresponding character
                        instrument["name"] = instrument["name"].replace("&amp;", "&")
                        instrument["name"] = instrument["name"].replace("&quot;", '"')
                        instrument["name"] = instrument["name"].replace("&apos;", "'")
                        instrument["name"] = instrument["name"].replace("&lt;", "<")
                        instrument["name"] = instrument["name"].replace("&gt;", ">")

                        new_instrument = Telescope(
                            make=make,
                            name=instrument["name"],
                            aperture_mm=float(instrument["diameter"]),
                            focal_length_mm=float(
                                instrument["diameter"] * instrument["fd"]
                            ),
                            obstruction_perc=float(obstruction_perc),
                            mount_type=instrument["mount_type"]["name"].lower(),
                            flip_image=bool(instrument["flip_image"]),
                            flop_image=bool(instrument["flop_image"]),
                            reverse_arrow_a=False,
                            reverse_arrow_b=False,
                        )
                        check_equipment_limits(new_instrument, TELESCOPE_LIMITS)
                    except (ValueError, TypeError, KeyError) as e:
                        # An upstream record we can't make sense of is
                        # skipped, not written through into config.
                        logger.warning("Skipping DeepskyLog instrument: %s", e)
                        skipped += 1
                        continue

                    try:
                        cfg.equipment.telescopes.index(new_instrument)
                    except ValueError:
                        cfg.equipment.telescopes.append(new_instrument)

                # Add the eyepieces from deepskylog
                eyepieces = pds.dsl_eyepieces(username)
                for eyepiece in eyepieces:
                    try:
                        # Convert the html special characters (ampersand, quote, ...) in eyepiece["name"]
                        # to the corresponding character
                        eyepiece["name"] = eyepiece["name"].replace("&amp;", "&")
                        eyepiece["name"] = eyepiece["name"].replace("&quot;", '"')
                        eyepiece["name"] = eyepiece["name"].replace("&apos;", "'")
                        eyepiece["name"] = eyepiece["name"].replace("&lt;", "<")
                        eyepiece["name"] = eyepiece["name"].replace("&gt;", ">")

                        make = eyepiece["eyepiece_make"]["name"]

                        new_eyepiece = Eyepiece(
                            make=make,
                            name=eyepiece["name"],
                            focal_length_mm=float(eyepiece["focalLength"]),
                            afov=float(eyepiece["apparentFOV"]),
                            field_stop=float(eyepiece["field_stop_mm"]),
                        )
                        check_equipment_limits(new_eyepiece, EYEPIECE_LIMITS)
                    except (ValueError, TypeError, KeyError) as e:
                        logger.warning("Skipping DeepskyLog eyepiece: %s", e)
                        skipped += 1
                        continue

                    try:
                        cfg.equipment.eyepieces.index(new_eyepiece)
                    except ValueError:
                        cfg.equipment.add_eyepiece(new_eyepiece)

                cfg.save_equipment()
                self.ui_queue.put("reload_config")

            success_message = _(
                "Equipment Imported, restart your MFNavis to use this new data"
            )
            if skipped:
                success_message += " " + _(
                    "%s entries were skipped because DeepskyLog had no usable values for them."
                ) % str(skipped)
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=success_message,
            )

        @app.route("/equipment/edit_eyepiece/<signed_int:eyepiece_id>")
        @auth_required
        def edit_eyepiece(eyepiece_id: int):
            eyepieces = config.Config().equipment.eyepieces
            if eyepiece_id >= 0:
                if eyepiece_id >= len(eyepieces):
                    return equipment_page_error(_("No such eyepiece"))
                eyepiece = eyepieces[eyepiece_id]
            else:
                # A new eyepiece starts blank rather than pre-filled with
                # zeros, which are not values any eyepiece may keep.
                eyepiece = submitted_eyepiece({})

            return app.jinja_env.get_template("edit_eyepiece.html").render(
                title=_("Edit Eyepiece"),
                eyepiece=eyepiece,
                eyepiece_id=eyepiece_id,
                limits=EYEPIECE_LIMITS,
            )

        @app.route("/equipment/add_eyepiece/<signed_int:eyepiece_id>", methods=["POST"])
        @auth_required
        def equipment_add_eyepiece(eyepiece_id: int):
            cfg = config.Config()

            try:
                eyepiece = eyepiece_from_form(request.form)
            except ValueError as e:
                # Hand the form back with the message and the values the
                # user typed, rather than claiming the save worked.
                return app.jinja_env.get_template("edit_eyepiece.html").render(
                    title=_("Edit Eyepiece"),
                    eyepiece=submitted_eyepiece(request.form),
                    eyepiece_id=eyepiece_id,
                    limits=EYEPIECE_LIMITS,
                    error_message=str(e),
                )

            try:
                if eyepiece_id >= 0:
                    cfg.equipment.update_eyepiece(eyepiece_id, eyepiece)
                else:
                    try:
                        index = cfg.equipment.eyepieces.index(eyepiece)
                        cfg.equipment.update_eyepiece(index, eyepiece)
                    except ValueError:
                        cfg.equipment.add_eyepiece(eyepiece)

                cfg.save_equipment()
                self.ui_queue.put("reload_config")
            except Exception as e:
                logger.exception("Error adding eyepiece")
                return app.jinja_env.get_template("equipment.html").render(
                    title=_("Equipment"),
                    equipment=config.Config().equipment,
                    error_message=_("Could not save eyepiece: %s") % e,
                )

            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=_("Eyepiece added, restart your MFNavis to use"),
            )

        @app.route("/equipment/delete_eyepiece/<int:eyepiece_id>")
        @auth_required
        def equipment_delete_eyepiece(eyepiece_id: int):
            cfg = config.Config()
            if not 0 <= eyepiece_id < len(cfg.equipment.eyepieces):
                return equipment_page_error(_("No such eyepiece"))
            cfg.equipment.eyepieces.pop(eyepiece_id)
            cfg.save_equipment()
            self.ui_queue.put("reload_config")
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=_(
                    "Eyepiece Deleted, restart your MFNavis to remove from menu"
                ),
            )

        @app.route("/equipment/edit_instrument/<signed_int:instrument_id>")
        @auth_required
        def edit_instrument(instrument_id: int):
            telescopes = config.Config().equipment.telescopes
            if instrument_id >= 0:
                if instrument_id >= len(telescopes):
                    return equipment_page_error(_("No such instrument"))
                telescope = telescopes[instrument_id]
            else:
                # A new instrument starts blank rather than pre-filled with
                # zeros, which are not values any instrument may keep.
                telescope = submitted_telescope({"mount_type": MOUNT_TYPES[0]})

            return app.jinja_env.get_template("edit_instrument.html").render(
                title=_("Edit Instrument"),
                telescope=telescope,
                instrument_id=instrument_id,
                limits=TELESCOPE_LIMITS,
            )

        @app.route(
            "/equipment/add_instrument/<signed_int:instrument_id>", methods=["POST"]
        )
        @auth_required
        def equipment_add_instrument(instrument_id: int):
            cfg = config.Config()

            try:
                instrument = telescope_from_form(request.form)
            except ValueError as e:
                # Hand the form back with the message and the values the
                # user typed, rather than claiming the save worked.
                return app.jinja_env.get_template("edit_instrument.html").render(
                    title=_("Edit Instrument"),
                    telescope=submitted_telescope(request.form),
                    instrument_id=instrument_id,
                    limits=TELESCOPE_LIMITS,
                    error_message=str(e),
                )

            try:
                if instrument_id >= 0:
                    replace_telescope(cfg.equipment, instrument_id, instrument)
                else:
                    try:
                        index = cfg.equipment.telescopes.index(instrument)
                        replace_telescope(cfg.equipment, index, instrument)
                    except ValueError:
                        cfg.equipment.telescopes.append(instrument)

                cfg.save_equipment()
                self.ui_queue.put("reload_config")
            except Exception as e:
                logger.exception("Error adding instrument")
                return app.jinja_env.get_template("equipment.html").render(
                    title=_("Equipment"),
                    equipment=config.Config().equipment,
                    error_message=_("Could not save instrument: %s") % e,
                )

            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=_("Instrument Added, restart your MFNavis to use"),
            )

        @app.route("/equipment/delete_instrument/<int:instrument_id>")
        @auth_required
        def equipment_delete_instrument(instrument_id: int):
            cfg = config.Config()
            if not 0 <= instrument_id < len(cfg.equipment.telescopes):
                return equipment_page_error(_("No such instrument"))
            cfg.equipment.remove_telescope(instrument_id)
            cfg.save_equipment()
            self.ui_queue.put("reload_config")
            return app.jinja_env.get_template("equipment.html").render(
                title=_("Equipment"),
                equipment=config.Config().equipment,
                success_message=_(
                    "Instrument Deleted, restart your MFNavis to remove from menu"
                ),
            )

        @app.route("/observations")
        @auth_required
        def obs_sessions():
            obs_db = ObservationsDatabase()
            if request.args.get("download", 0) == "1":
                # Download all as TSV
                observations = obs_db.observations_as_tsv()

                response = make_response(observations)
                response.headers["Content-Disposition"] = (
                    "attachment; filename=observations.tsv"
                )
                response.headers["Content-Type"] = "text/tsv"
                return response

            # regular html page of sessions
            sessions = obs_db.get_sessions()
            metadata = {
                "sess_count": len(sessions),
                "object_count": sum(x["observations"] for x in sessions),
                "total_duration": sum(x["duration"] for x in sessions),
            }
            return app.jinja_env.get_template("obs_sessions.html").render(
                title=_("Observations"), sessions=sessions, metadata=metadata
            )

        @app.route("/observations/<session_id>")
        @auth_required
        def obs_session(session_id):
            obs_db = ObservationsDatabase()
            if request.args.get("download", 0) == "1":
                # Download all as TSV
                observations = obs_db.observations_as_tsv(session_id)

                response = make_response(observations)
                response.headers["Content-Disposition"] = (
                    f"attachment; filename=observations_{session_id}.tsv"
                )
                response.headers["Content-Type"] = "text/tsv"
                return response

            session = obs_db.get_sessions(session_id)[0]
            objects = obs_db.get_logs_by_session(session_id)
            ret_objects = []
            for obj in objects:
                obj_ = dict(obj)
                obj_notes = json.loads(obj_["notes"])
                obj_["notes"] = "<br>".join(
                    [f"{key}: {value}" for key, value in obj_notes.items()]
                )
                ret_objects.append(obj_)
            return app.jinja_env.get_template("obs_session_log.html").render(
                title=_("Session Log"), session=session, objects=ret_objects
            )

        @app.route("/tools")
        @auth_required
        def tools():
            return app.jinja_env.get_template("tools.html").render(title=_("Tools"))

        from PiFinder.web_cache_download import register_cache_download_routes

        register_cache_download_routes(app)

        from PiFinder.web_fan_control import register_fan_control_routes

        register_fan_control_routes(app)

        @app.route("/livecam")
        @auth_required
        def livecam():
            if hasattr(self.shared_state, "set_livecam_settings"):
                settings = settings_from_config(config.Config())
                # settings_from_config forces processing_enabled back to its
                # session default. Carry forward the live value so reopening the
                # page does not silently disable preview processing. Solver
                # preprocessing is persisted and restored from config.
                if hasattr(self.shared_state, "livecam_settings"):
                    live = self.shared_state.livecam_settings() or {}
                    for key in SESSION_ONLY_KEYS:
                        if key in live:
                            settings[key] = live[key]
                self.shared_state.set_livecam_settings(settings)
            return app.jinja_env.get_template("livecam.html").render(title=_("LiveCam"))

        def _indi_json_response(ok=True, message="", error=""):
            status = 200 if ok else 400
            return jsonify({"ok": ok, "message": message, "error": error}), status

        def _indi_config_values(onstep_props=None, resolve_transport=False):
            cfg = config.Config()
            cfg.load_config()
            profile_info = sys_utils.get_indi_profile_drivers()
            device_name = sys_utils.get_indi_profile_device_name()
            # Keep the Web Manager lookup key and user-defined profile names intact.
            profile_name = profile_info.get("profile") or ""
            if profile_name.casefold() in {"mf_pifinder", "pifinder"}:
                profile_name = PRODUCT_NAME
            values = {
                "indi_profile_name": profile_name,
                "indi_profile_drivers": profile_info.get("drivers", []),
                "device_name": device_name,
                "is_onstepx_driver": sys_utils.is_onstepx_device_name(device_name),
                "connection_type": cfg.get_option("onstep_connection_type", "network"),
                "network_host": cfg.get_option("onstep_network_host", ""),
                "network_port": int(cfg.get_option("onstep_network_port", 9999)),
                "serial_port": cfg.get_option("onstep_serial_port", ""),
                "serial_baud": int(cfg.get_option("onstep_serial_baud", 9600)),
                "serial_baud_rates": sys_utils.ONSTEP_SERIAL_BAUD_RATES,
                "server_host": cfg.get_option("mount_control_indi_host", "localhost"),
                "server_port": int(cfg.get_option("mount_control_indi_port", 7624)),
                "mount_type": cfg.get_option("mount_type", "Alt/Az"),
                "manual_slew_rate": _mount_control_status().get("manual_slew_rate", 7),
                "pulse_guide_rate": cfg.get_option("indi_pulse_guide_rate", 0.5),
                "skysafari_lx200_mount_code": cfg.get_option(
                    "skysafari_lx200_mount_code", "auto"
                ),
                "skysafari_indi_sync": bool(
                    cfg.get_option("skysafari_indi_sync", True)
                ),
                "skysafari_planet_track_freq": bool(
                    cfg.get_option("skysafari_planet_track_freq", True)
                ),
                "indi_goto_refine_accuracy_arcmin": float(
                    cfg.get_option("indi_goto_refine_accuracy_arcmin", 1.0)
                ),
                "indi_goto_method": cfg.get_option("indi_goto_method", "mfnavis"),
                "indi_goto_allow_unaligned_imu": bool(
                    cfg.get_option("indi_goto_allow_unaligned_imu", False)
                ),
                "indi_tracking_guide_enabled": bool(
                    cfg.get_option("indi_tracking_guide_enabled", True)
                ),
                "indi_tracking_guide_goto_recovery_enabled": bool(
                    cfg.get_option("indi_tracking_guide_goto_recovery_enabled", True)
                ),
                "indi_tracking_guide_manual_retarget_enabled": bool(
                    cfg.get_option("indi_tracking_guide_manual_retarget_enabled", True)
                ),
                "indi_guide_pulse_invert_we": bool(
                    cfg.get_option("indi_guide_pulse_invert_we", False)
                ),
                "indi_guide_pulse_invert_ns": bool(
                    cfg.get_option("indi_guide_pulse_invert_ns", False)
                ),
                "indi_pifinder_goto_max_gotos": int(
                    cfg.get_option("indi_pifinder_goto_max_gotos", 10)
                ),
            }
            effective = None
            if resolve_transport or onstep_props is not None:
                if onstep_props is not None:
                    effective = sys_utils.parse_indi_onstep_connection_properties(
                        onstep_props, device_name=device_name
                    )
                if effective is None:
                    effective = sys_utils.read_saved_indi_onstep_connection_config(
                        device_name=device_name
                    )
            if effective is not None:
                values["connection_type"] = effective["connection_type"]
                values["connection_config_source"] = effective.get("source", "")
                if effective["connection_type"] == sys_utils.ONSTEP_CONNECTION_USB:
                    values["serial_port"] = effective["serial_port"]
                    values["serial_baud"] = effective["serial_baud"]
                else:
                    values["network_host"] = effective["network_host"]
                    values["network_port"] = effective["network_port"]
            return values

        def _onstep_property_name(property_name, indi_cfg=None):
            device_name = (
                indi_cfg.get("device_name")
                if indi_cfg is not None
                else sys_utils.get_indi_profile_device_name()
            )
            return f"{device_name}.{property_name}"

        def _onstep_property_on(property_name, indi_cfg=None):
            return f"{_onstep_property_name(property_name, indi_cfg)}=On"

        def _require_onstepx_driver(indi_cfg):
            if not indi_cfg["is_onstepx_driver"]:
                raise ValueError(
                    _(
                        "This INDI profile uses %(driver)s. OnStepX controls are "
                        "available only when the active profile driver is LX200 OnStepX."
                    )
                    % {"driver": indi_cfg["device_name"] or _("unknown driver")}
                )

        def _clock_trusted_for_display():
            # A user-set manual time counts as trusted (it is exactly what
            # mount time sync will send); otherwise the boot-scoped chrony
            # trust marker decides (A4).
            try:
                if bool(self.shared_state.datetime_is_manual()):
                    return True
            except Exception:
                pass
            return gps_time_sync.read_clock_trust_marker() is not None

        def _pifinder_location_time_values():
            source = _("Current time")
            lat = lon = elev = ""
            location_locked = False
            source_type = "none"
            try:
                location = self.shared_state.location()
            except Exception:
                location = None

            if location and getattr(location, "lock", False):
                lat = location.lat
                lon = location.lon
                elev = location.altitude if location.altitude is not None else 0
                source = _("GPS / loaded location")
                source_type = "gps_locked"
                location_locked = True
            else:
                cfg = config.Config()
                cfg.load_config()
                default_location = cfg.locations.default_location
                if default_location:
                    lat = default_location.latitude
                    lon = default_location.longitude
                    elev = default_location.height
                    source = _(
                        "Default location fallback: %(name)s",
                        name=default_location.name,
                    )
                    source_type = "default_location"

            return {
                "latitude": lat,
                "longitude": lon,
                "elevation": elev,
                "utc_time": _current_pifinder_utc_datetime()
                .replace(microsecond=0)
                .strftime("%Y-%m-%dT%H:%M:%S"),
                "source": source,
                "source_type": source_type,
                "location_locked": location_locked,
                "lock_status": _("Locked") if location_locked else _("Not locked"),
            }

        def _current_pifinder_utc_datetime():
            try:
                pifinder_dt = self.shared_state.datetime()
            except Exception:
                logger.exception("Could not read MFNavis shared datetime")
                pifinder_dt = None

            if pifinder_dt is None:
                return datetime.now(timezone.utc)
            return sys_utils.parse_indi_utc_datetime(pifinder_dt)

        def _onstep_location_display(onstep_props):
            return sys_utils.format_onstep_location_display_with_cache(onstep_props)

        def _onstep_effective_location(onstep_props):
            return sys_utils.effective_onstep_location(onstep_props)

        def _onstep_effective_location_display(onstep_props):
            return sys_utils.format_effective_onstep_location(onstep_props)

        def _onstep_location_matches(
            onstep_props,
            latitude,
            longitude,
            tolerance=sys_utils.ONSTEP_LOCATION_READBACK_TOLERANCE_DEGREES,
            indi_cfg=None,
        ):
            return sys_utils.onstep_location_readback_matches(
                onstep_props.get(
                    _onstep_property_name("GEOGRAPHIC_COORD.LAT", indi_cfg)
                ),
                onstep_props.get(
                    _onstep_property_name("GEOGRAPHIC_COORD.LONG", indi_cfg)
                ),
                latitude,
                longitude,
                tolerance_degrees=tolerance,
            )

        def _read_indi_onstep_properties(indi_cfg):
            return sys_utils.get_indi_onstep_properties(
                server_host=indi_cfg["server_host"],
                server_port=indi_cfg["server_port"],
                device_name=indi_cfg["device_name"],
            )

        def _refresh_indi_onstep_properties(indi_cfg):
            with self._indi_properties_lock:
                if self._indi_properties_refresh_running:
                    return
                self._indi_properties_refresh_running = True

            def refresh():
                try:
                    properties = _read_indi_onstep_properties(indi_cfg)
                    # A failed/empty read must not erase the last known-good
                    # display values while INDI is reconnecting.
                    if properties:
                        with self._indi_properties_lock:
                            self._indi_properties_cache = properties
                except Exception:
                    logger.exception("Could not refresh INDI properties")
                finally:
                    with self._indi_properties_lock:
                        self._indi_properties_refresh_running = False

            threading.Thread(
                target=refresh, name="IndiPropertyRefresh", daemon=True
            ).start()

        def _get_indi_onstep_properties(indi_cfg):
            """Return cached properties immediately and refresh them in background."""
            _refresh_indi_onstep_properties(indi_cfg)
            with self._indi_properties_lock:
                return dict(self._indi_properties_cache)

        def _mount_control_status():
            try:
                with open(
                    utils.runtime_dir / "mount_control_status.json",
                    encoding="utf-8",
                ) as status_in:
                    return json.load(status_in)
            except (FileNotFoundError, json.JSONDecodeError, OSError):
                return {}

        def _goto_guide_status():
            try:
                with open(
                    utils.runtime_dir / "indi_goto_guide_status.json",
                    encoding="utf-8",
                ) as status_in:
                    return json.load(status_in)
            except (FileNotFoundError, json.JSONDecodeError, OSError):
                return {}

        def _pointing_coordinate_status():
            """Flatten pointing_coordinate_status.json into display strings.

            Written by the pointing coordinate service in the pos_server
            process; read-only here. Used both for first render and the
            /indi/current_values poll so the two stay in sync.
            """
            try:
                with open(
                    utils.runtime_dir / "pointing_coordinate_status.json",
                    encoding="utf-8",
                ) as status_in:
                    raw = json.load(status_in)
            except (FileNotFoundError, json.JSONDecodeError, OSError):
                raw = {}

            current = raw.get("current") or {}
            health = raw.get("health") or {}
            warnings = health.get("warnings") or []

            def _fmt(value, digits):
                try:
                    return f"{float(value):.{digits}f}"
                except (TypeError, ValueError):
                    return "-"

            last_reset_at = raw.get("last_reset_at")
            try:
                last_reset = (
                    time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(last_reset_at))
                    if last_reset_at
                    else "-"
                )
            except (TypeError, ValueError, OSError):
                last_reset = "-"

            return {
                "available": bool(raw),
                "selected_source": raw.get("selected_source") or "-",
                "mode": raw.get("mode") or "-",
                "quality": current.get("quality") or "-",
                "ra_deg": _fmt(current.get("ra"), 4),
                "dec_deg": _fmt(current.get("dec"), 4),
                "mount_separation": _fmt(health.get("mount_separation_degrees"), 2),
                "imu_mount_separation": _fmt(
                    health.get("imu_mount_separation_degrees"), 2
                ),
                "warnings": (", ".join(str(w) for w in warnings) if warnings else "-"),
                "last_reset": last_reset,
            }

        def _write_backlash_stop_request():
            utils.create_path(utils.runtime_dir)
            payload = {"requested_at": time.time(), "source": "web"}
            tmp_path = WEB_BACKLASH_STOP_REQUEST_FILE.with_name(
                f"{WEB_BACKLASH_STOP_REQUEST_FILE.name}.{os.getpid()}.tmp"
            )
            with open(tmp_path, "w", encoding="utf-8") as stop_out:
                json.dump(payload, stop_out)
                stop_out.flush()
            tmp_path.replace(WEB_BACKLASH_STOP_REQUEST_FILE)

        def _write_pointing_reset_request():
            utils.create_path(utils.runtime_dir)
            payload = {"requested_at": time.time(), "source": "web"}
            tmp_path = WEB_POINTING_RESET_REQUEST_FILE.with_name(
                f"{WEB_POINTING_RESET_REQUEST_FILE.name}.{os.getpid()}.tmp"
            )
            with open(tmp_path, "w", encoding="utf-8") as reset_out:
                json.dump(payload, reset_out)
                reset_out.flush()
            tmp_path.replace(WEB_POINTING_RESET_REQUEST_FILE)

        def _parse_backlash_value(value):
            try:
                if value in (None, ""):
                    return ""
                return int(float(value))
            except (TypeError, ValueError):
                return ""

        def _onstep_first_property_value(onstep_props, property_names, indi_cfg):
            for property_name in property_names:
                value = onstep_props.get(_onstep_property_name(property_name, indi_cfg))
                if value not in (None, ""):
                    return value
            return None

        def _onstep_backlash_values(onstep_props, indi_cfg):
            return {
                "ra": _parse_backlash_value(
                    _onstep_first_property_value(
                        onstep_props,
                        sys_utils.ONSTEP_BACKLASH_RA_FALLBACK_PROPERTIES,
                        indi_cfg,
                    )
                ),
                "de": _parse_backlash_value(
                    _onstep_first_property_value(
                        onstep_props,
                        sys_utils.ONSTEP_BACKLASH_DE_FALLBACK_PROPERTIES,
                        indi_cfg,
                    )
                ),
            }

        def _onstep_mount_state(onstep_props, indi_cfg):
            return sys_utils.parse_onstep_home_park_state(
                status_text=onstep_props.get(
                    _onstep_property_name("OnStep Status.Park", indi_cfg)
                ),
                park_switch=onstep_props.get(
                    _onstep_property_name("TELESCOPE_PARK.PARK", indi_cfg)
                ),
                unpark_switch=onstep_props.get(
                    _onstep_property_name("TELESCOPE_PARK.UNPARK", indi_cfg)
                ),
                raw_status=onstep_props.get(
                    _onstep_property_name("OnStep Status.:GU# return", indi_cfg)
                ),
            )

        def _validate_backlash_form_value(name):
            try:
                value = int(float(request.form.get(name) or "0"))
            except ValueError as exc:
                raise ValueError(_("Backlash must be a number")) from exc
            if not WEB_BACKLASH_MIN_VALUE <= value <= WEB_BACKLASH_MAX_VALUE:
                raise ValueError(
                    _("Backlash must be between 0 and %(max)d")
                    % {"max": WEB_BACKLASH_MAX_VALUE}
                )
            return value

        def _multipoint_align_status():
            status = _mount_control_status()
            align_status = status.get("multipoint_align")
            return align_status if isinstance(align_status, dict) else {}

        def _queue_mount_command(command):
            if self.mountcontrol_queue is None:
                raise RuntimeError(_("Mount-control process is not available"))
            self.mountcontrol_queue.put(command)

        def _wait_for_onstep_location_match(indi_cfg, latitude, longitude, timeout=5.0):
            deadline = time.monotonic() + timeout
            onstep_props = {}
            while True:
                onstep_props = _read_indi_onstep_properties(indi_cfg)
                if _onstep_location_matches(
                    onstep_props,
                    latitude,
                    longitude,
                    indi_cfg=indi_cfg,
                ):
                    return onstep_props
                if time.monotonic() >= deadline:
                    return onstep_props
                time.sleep(0.5)

        def _indi_location_time_sync_status():
            with self._indi_location_time_sync_lock:
                return dict(self._indi_location_time_sync_status)

        def _start_indi_location_time_sync(lat, lon, elev, utc_time, indi_cfg):
            """Start one bounded location/time sync without blocking HTTP."""
            running_message = _("Location and UTC time sync is running")
            success_message = _("Location and UTC time sent via INDI")
            readback_message = _("Location/time sent; reading back mount values")
            with self._indi_location_time_sync_lock:
                if self._indi_location_time_sync_status["state"] == "running":
                    return False
                self._indi_location_time_sync_status = {
                    "state": "running",
                    "message": running_message,
                    "updated_at": time.time(),
                }

            def sync():
                try:
                    result = sys_utils.apply_indi_onstep_location_time(
                        latitude=lat,
                        longitude=lon,
                        elevation=elev,
                        utc_datetime=utc_time,
                        server_host=indi_cfg["server_host"],
                        server_port=indi_cfg["server_port"],
                        device_name=indi_cfg["device_name"],
                    )
                    if not result.get("ok"):
                        raise RuntimeError(
                            result.get("stderr")
                            or result.get("stdout")
                            or "INDI location/time sync failed"
                        )
                    with self._indi_location_time_sync_lock:
                        self._indi_location_time_sync_status["message"] = (
                            readback_message
                        )
                        self._indi_location_time_sync_status["updated_at"] = time.time()
                    onstep_props = _wait_for_onstep_location_match(
                        indi_cfg, lat, lon, timeout=8.0
                    )
                    # The readback belongs to this sync, so publish it directly
                    # instead of waiting for a later five-second cache refresh.
                    if onstep_props:
                        with self._indi_properties_lock:
                            self._indi_properties_cache = dict(onstep_props)
                    sys_utils.write_onstep_location_cache(lat, lon, elev, utc_time)
                    state, message = "succeeded", success_message
                except Exception as exc:
                    logger.exception("INDI location/time sync failed")
                    state, message = "failed", str(exc)
                with self._indi_location_time_sync_lock:
                    self._indi_location_time_sync_status = {
                        "state": state,
                        "message": message,
                        "updated_at": time.time(),
                    }

            worker = threading.Thread(
                target=sync, name="IndiLocationTimeSync", daemon=True
            )
            worker.start()
            return True

        def _render_indi_page(status_message="", error_message="", onstep_props=None):
            indi_cfg = _indi_config_values(resolve_transport=True)
            manager_host = urlsplit(request.host_url).hostname or "localhost"
            if ":" in manager_host:
                manager_host = f"[{manager_host}]"

            try:
                ap_clients = self.network.get_ap_clients()
            except Exception:
                logger.exception("Could not get AP clients for INDI setup")
                ap_clients = []

            if onstep_props is None:
                onstep_props = _get_indi_onstep_properties(indi_cfg)
            indi_cfg = _indi_config_values(onstep_props=onstep_props)
            backlash_values = _onstep_backlash_values(onstep_props, indi_cfg)
            return app.jinja_env.get_template("indi_mount.html").render(
                title=_("INDI"),
                indi_web_manager_url=f"http://{manager_host}:8624/",
                **indi_cfg,
                serial_ports=sys_utils.list_onstep_serial_ports(),
                ap_clients=ap_clients,
                onstep_props=onstep_props,
                onstep_device_name=indi_cfg["device_name"],
                onstep_location_display=_onstep_location_display(onstep_props),
                onstep_effective_location_display=_onstep_effective_location_display(
                    onstep_props
                ),
                onstep_effective_location=_onstep_effective_location(onstep_props),
                onstep_mount_state=_onstep_mount_state(onstep_props, indi_cfg),
                pifinder_location_time=_pifinder_location_time_values(),
                location_time_sync_status=_indi_location_time_sync_status(),
                backlash_values=backlash_values,
                limit_values=indi_limits.limit_values(
                    onstep_props, indi_cfg["device_name"]
                ),
                align_stars=BRIGHT_ALIGN_STARS,
                multipoint_align=_multipoint_align_status(),
                mount_control_status=_mount_control_status(),
                goto_guide_status=_goto_guide_status(),
                pointing_coordinate_status=_pointing_coordinate_status(),
                web_motion_keepalive_ms=int(WEB_MOTION_KEEPALIVE_INTERVAL * 1000),
                goto_rate_percentages=sys_utils.ONSTEPX_GOTO_PERCENTAGES,
                slew_rate_labels=[
                    "Off",
                    "1/2x - VSlow",
                    "1x - Slow",
                    "2x",
                    "4x",
                    "8x - Center",
                    "20x - Find",
                    "48x - Fast",
                    "1/2 Max - VFast",
                    "Max",
                ],
                status_message=status_message,
                error_message=error_message,
            )

        @app.route("/indi")
        @auth_required
        def indi_page():
            return _render_indi_page()

        @app.route("/tools/indi_mount")
        @auth_required
        def indi_mount_setup_redirect():
            return redirect("/indi")

        @app.route("/indi/current_values")
        @auth_required
        def indi_current_values():
            indi_cfg = _indi_config_values(resolve_transport=True)
            onstep_props = _get_indi_onstep_properties(indi_cfg)
            indi_cfg = _indi_config_values(onstep_props=onstep_props)
            return jsonify(
                {
                    "ok": True,
                    "clock_trusted": _clock_trusted_for_display(),
                    "mount_type": indi_cfg["mount_type"],
                    "onstep_device_name": indi_cfg["device_name"],
                    "is_onstepx_driver": indi_cfg["is_onstepx_driver"],
                    "pifinder_location_time": _pifinder_location_time_values(),
                    "location_time_sync_status": _indi_location_time_sync_status(),
                    "onstep_props": onstep_props,
                    "onstep_location_display": _onstep_location_display(onstep_props),
                    "onstep_effective_location": _onstep_effective_location(
                        onstep_props
                    ),
                    "onstep_effective_location_display": (
                        _onstep_effective_location_display(onstep_props)
                    ),
                    "onstep_mount_state": _onstep_mount_state(onstep_props, indi_cfg),
                    "backlash_values": _onstep_backlash_values(onstep_props, indi_cfg),
                    "limit_values": indi_limits.limit_values(
                        onstep_props, indi_cfg["device_name"]
                    ),
                    "align_stars": BRIGHT_ALIGN_STARS,
                    "multipoint_align": _multipoint_align_status(),
                    "mount_control_status": _mount_control_status(),
                    "goto_guide_status": _goto_guide_status(),
                    "pointing_coordinate_status": _pointing_coordinate_status(),
                }
            )

        @app.route("/indi/smooth_tracking", methods=["GET", "POST"])
        @auth_required
        def indi_smooth_tracking():
            from PiFinder.smooth_tracking_runtime import public_status
            from PiFinder.tracking_contracts import TrackingProfile

            if request.method == "GET":
                local_candidate = None
                if hasattr(self.shared_state, "tracking_alignment"):
                    from PiFinder.tracking_targets import local_optical_candidate

                    local_candidate = local_optical_candidate(
                        self.shared_state, config.Config()
                    )
                return jsonify(
                    {
                        "ok": True,
                        "configured_mode": config.Config().get_option(
                            "smooth_tracking_mode", "active"
                        ),
                        "target_integration_enabled": config.Config().get_option(
                            "smooth_tracking_target_integration_enabled", False
                        ),
                        "local_optical_candidate": local_candidate,
                        "alignment": self.shared_state.tracking_alignment()["status"]
                        if hasattr(self.shared_state, "tracking_alignment")
                        else None,
                        **public_status(self.shared_state.smooth_tracking()),
                    }
                )
            payload = request.get_json(silent=True) or request.form.to_dict()
            action = payload.get("action")
            try:
                if action == "configure":
                    mode = payload.get("mode", "off")
                    if mode not in {"off", "shadow", "active"}:
                        raise ValueError("mode must be off, shadow or active")
                    cfg = config.Config()
                    options = {"smooth_tracking_mode": mode}
                    if "target_integration_enabled" in payload:
                        if type(payload["target_integration_enabled"]) is not bool:
                            raise ValueError(
                                "target_integration_enabled must be a boolean"
                            )
                        options["smooth_tracking_target_integration_enabled"] = payload[
                            "target_integration_enabled"
                        ]
                    if "alignment_solve_wait_max_s" in payload:
                        wait = float(payload["alignment_solve_wait_max_s"])
                        if not math.isfinite(wait) or not 0 < wait <= 300:
                            raise ValueError("invalid alignment solve wait")
                        options["alignment_solve_wait_max_s"] = wait
                    if "profile" in payload:
                        profile = payload["profile"]
                        if isinstance(profile, str):
                            profile = json.loads(profile)
                        TrackingProfile.from_dict(profile)
                        options["smooth_tracking_profile"] = profile
                    else:
                        profile = cfg.get_option("smooth_tracking_profile", {}) or {}
                    checked = TrackingProfile.from_dict(profile)
                    if mode == "active" and not (
                        checked.verified or checked.equipment_verified
                    ):
                        raise ValueError("active requires a verified equipment profile")
                    for name in ("prediction", "axis_recovery", "goto_recovery"):
                        if name in payload:
                            if type(payload[name]) is not bool:
                                raise ValueError(f"{name} must be a boolean")
                            options[f"smooth_tracking_{name}_enabled"] = payload[name]
                    # Configuration never arms motion and cancels the old session.
                    self.shared_state.smooth_tracking("stop", "configuration_changed")
                    cfg.set_options(options)
                    return jsonify({"ok": True, "armed": False, "mode": mode})
                if action not in {"start", "stop", "calibrate", "align"}:
                    raise ValueError(
                        "action must be configure, start, stop, calibrate or align"
                    )
                if self.goto_guide_queue is None:
                    raise ValueError("GoTo/Guide service unavailable")
                command = {"type": f"smooth_tracking_{action}"}
                if action in {"start", "calibrate", "align"}:
                    ra, dec = float(payload["ra"]), float(payload["dec"])
                    if not math.isfinite(ra) or not math.isfinite(dec) or abs(dec) > 90:
                        raise ValueError("invalid target coordinates")
                    if payload.get("frame") not in {"catalog", "of_date"}:
                        raise ValueError("explicit coordinate frame required")
                    command.update(ra=ra, dec=dec, frame=payload["frame"])
                    if "body" in payload:
                        if not isinstance(payload["body"], str):
                            raise ValueError("body must be a string")
                        command["body"] = payload["body"] or None
                    if "identify_planets" in payload:
                        if type(payload["identify_planets"]) is not bool:
                            raise ValueError("identify_planets must be a boolean")
                        command["identify_planets"] = payload["identify_planets"]
                if action == "align":
                    from PiFinder.tracking_alignment import (
                        alignment_command,
                        INTEGRATION_OPTION,
                    )

                    if not config.Config().get_option(INTEGRATION_OPTION, False):
                        raise ValueError("target integration is disabled")
                    command = alignment_command(
                        ra,
                        dec,
                        frame=payload["frame"],
                        body=command.get("body"),
                        identify_planets=command.get("identify_planets", True),
                        origin="web",
                    )
                self.goto_guide_queue.put(command)
                return jsonify(
                    {
                        "ok": True,
                        "queued": True,
                        "request_id": command.get("request_id"),
                    }
                ), 202
            except (ValueError, TypeError, KeyError) as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400

        @app.route("/indi/pointing_status")
        @auth_required
        def indi_pointing_status():
            # Lightweight ~1 Hz poll for the values that change second-to-second:
            # the Pointing Coordinate Service card plus the live mount/goto
            # status. All three are cheap status-file reads with no INDI property
            # shell-out (unlike the 5 s /indi/current_values poll), so they can
            # refresh far more often for a near real-time view.
            return jsonify(
                {
                    "ok": True,
                    "pointing_coordinate_status": _pointing_coordinate_status(),
                    "mount_control_status": _mount_control_status(),
                    "goto_guide_status": _goto_guide_status(),
                    "location_time_sync_status": _indi_location_time_sync_status(),
                }
            )

        @app.route("/indi/location_time/status")
        @auth_required
        def indi_location_time_status():
            """Cheap completion poll, independent of INDI property reads."""
            return jsonify(
                {
                    "ok": True,
                    "location_time_sync_status": _indi_location_time_sync_status(),
                }
            )

        @app.route("/indi/skysafari", methods=["POST"])
        @auth_required
        def indi_skysafari_update():
            mount_code = (
                request.form.get("skysafari_lx200_mount_code") or "auto"
            ).strip()
            if mount_code != "auto":
                mount_code = mount_code.upper()
            if mount_code not in ("auto", "A", "P", "G"):
                return _render_indi_page(
                    error_message=_("Invalid SkySafari mount status code")
                )

            cfg = config.Config()
            cfg.load_config()
            cfg.set_option("skysafari_lx200_mount_code", mount_code)
            cfg.set_option(
                "skysafari_indi_sync",
                request.form.get("skysafari_indi_sync") == "on",
            )
            cfg.set_option(
                "skysafari_planet_track_freq",
                request.form.get("skysafari_planet_track_freq") == "on",
            )
            self.ui_queue.put("reload_config")
            return _render_indi_page(_("SkySafari mount settings applied"))

        @app.route("/indi/goto_guide", methods=["POST"])
        @auth_required
        def indi_goto_guide_update():
            goto_method = config.normalize_goto_method(
                (request.form.get("indi_goto_method") or "").strip()
            )
            if goto_method not in ("off", "indi_mount", "mfnavis"):
                return _render_indi_page(error_message=_("Invalid INDI GoTo method"))

            try:
                refine_accuracy_arcmin = float(
                    request.form.get("indi_goto_refine_accuracy_arcmin") or "1.0"
                )
                if refine_accuracy_arcmin <= 0:
                    raise ValueError("Refine accuracy must be greater than zero")
            except ValueError as e:
                logger.warning("Could not apply GoTo / Guide settings: %s", e)
                return _render_indi_page(error_message=str(e))

            cfg = config.Config()
            cfg.load_config()
            cfg.set_option("indi_goto_method", goto_method)
            cfg.set_option(
                "indi_goto_allow_unaligned_imu",
                request.form.get("indi_goto_allow_unaligned_imu") == "on",
            )
            # One accuracy controls arrival and subsequent tracking. Mirror the
            # retired key for an older process still running during an upgrade.
            cfg.set_options(
                {
                    "indi_goto_refine_accuracy_arcmin": refine_accuracy_arcmin,
                    "indi_tracking_guide_threshold_arcmin": refine_accuracy_arcmin,
                }
            )
            cfg.set_option(
                "indi_tracking_guide_enabled",
                request.form.get("indi_tracking_guide_enabled") == "on",
            )
            cfg.set_option(
                "indi_tracking_guide_goto_recovery_enabled",
                request.form.get("indi_tracking_guide_goto_recovery_enabled") == "on",
            )
            cfg.set_option(
                "indi_tracking_guide_manual_retarget_enabled",
                request.form.get("indi_tracking_guide_manual_retarget_enabled") == "on",
            )
            cfg.set_option(
                "indi_guide_pulse_invert_we",
                request.form.get("indi_guide_pulse_invert_we") == "on",
            )
            cfg.set_option(
                "indi_guide_pulse_invert_ns",
                request.form.get("indi_guide_pulse_invert_ns") == "on",
            )
            try:
                max_gotos = int(request.form.get("indi_pifinder_goto_max_gotos") or 10)
            except (TypeError, ValueError):
                max_gotos = 10
            cfg.set_option("indi_pifinder_goto_max_gotos", max(1, min(50, max_gotos)))
            self.ui_queue.put("reload_config")
            # The web form writes the persistent setting. Clear any runtime
            # keypad/keyboard/Web-Remote choice in the main UI so its state bar
            # and the GoTo/Guide service use the newly saved value at once.
            self.ui_queue.put("clear_goto_method_override")
            if self.goto_guide_queue is not None:
                self.goto_guide_queue.put({"type": "reload_config"})
            return _render_indi_page(_("INDI GoTo / Guide settings applied"))

        @app.route("/indi/goto_guide/suspend", methods=["POST"])
        @auth_required
        def indi_goto_guide_suspend():
            action = (request.form.get("action") or "suspend").strip()
            if action not in ("suspend", "resume"):
                return _indi_json_response(ok=False, error=_("Invalid action"))
            if self.goto_guide_queue is None:
                return _indi_json_response(
                    ok=False, error=_("GoTo/Guide service unavailable")
                )
            self.goto_guide_queue.put({"type": f"{action}_tracking_guide"})
            return _indi_json_response(
                message=_("Guide paused") if action == "suspend" else _("Guide resumed")
            )

        @app.route("/indi/driver", methods=["POST"])
        @auth_required
        def indi_mount_update():
            connection_type = (request.form.get("connection_type") or "network").strip()
            serial_port = (request.form.get("serial_port") or "").strip()
            serial_manual = (request.form.get("serial_manual") or "").strip()
            serial_baud_value = request.form.get("serial_baud") or "9600"
            network_host = (request.form.get("network_host") or "").strip()
            network_manual = (request.form.get("network_manual") or "").strip()
            server_host = (request.form.get("server_host") or "localhost").strip()

            if serial_port == "__manual__":
                serial_port = serial_manual
            if network_host == "__manual__":
                network_host = network_manual

            try:
                network_port = int(request.form.get("network_port") or "9999")
                server_port = int(request.form.get("server_port") or "7624")
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)

                if (
                    connection_type == sys_utils.ONSTEP_CONNECTION_USB
                    and serial_port == sys_utils.ONSTEP_SERIAL_AUTO_VALUE
                ):
                    cfg = config.Config()
                    cfg.load_config()
                    # main creates the queue even when its consumer is off.
                    # Never report a search as started in that state.
                    if not cfg.get_option("mount_control", False):
                        raise RuntimeError(
                            _(
                                "Mount Control is off. Enable Mount Control in "
                                "the device settings and restart MFNavis before "
                                "using Serial Auto."
                            )
                        )
                    if not sys_utils.is_local_indi_server_host(server_host):
                        raise ValueError(
                            "Serial Auto discovery requires a local INDI server"
                        )
                    if server_host.strip().lower() != str(
                        indi_cfg["server_host"]
                    ).strip().lower() or server_port != int(indi_cfg["server_port"]):
                        raise ValueError(
                            "Apply the local INDI server endpoint before using Auto"
                        )
                    if self.mountcontrol_queue is None:
                        raise RuntimeError(_("Mount-control process is not available"))
                    # The page cache can still be empty just after a driver
                    # starts. Read the driver directly for this precheck.
                    onstep_props = sys_utils.get_indi_onstep_properties(
                        server_host=server_host,
                        server_port=server_port,
                        device_name=indi_cfg["device_name"],
                    )
                    if (
                        f"{indi_cfg['device_name']}.CONNECTION.CONNECT"
                        not in onstep_props
                    ):
                        raise RuntimeError(
                            _(
                                "Start the OnStepX profile in INDI Web Manager "
                                "before using Serial Auto."
                            )
                        )
                    discovery_state = str(
                        _mount_control_status().get("serial_discovery_state", "")
                    ).lower()
                    if discovery_state in {
                        "precheck",
                        "disconnecting",
                        "scanning",
                        "applying",
                        "verifying",
                        "rollback",
                    }:
                        raise RuntimeError("Serial discovery is already running")
                    self.mountcontrol_queue.put({"type": "discover_serial_connection"})
                    return _render_indi_page(
                        _(
                            "OnStep serial port and communication-speed discovery "
                            "started"
                        )
                    )

                if (
                    connection_type == sys_utils.ONSTEP_CONNECTION_USB
                    and serial_baud_value == sys_utils.ONSTEP_SERIAL_AUTO_VALUE
                ):
                    raise ValueError(
                        "Select Auto for the serial port, or choose a concrete baud rate"
                    )
                serial_baud = (
                    int(serial_baud_value)
                    if connection_type == sys_utils.ONSTEP_CONNECTION_USB
                    else sys_utils.DEFAULT_ONSTEP_SERIAL_BAUD
                )
                result = sys_utils.apply_indi_onstep_connection(
                    connection_type=connection_type,
                    serial_port=serial_port,
                    serial_baud=serial_baud,
                    network_host=network_host,
                    network_port=network_port,
                    server_host=server_host,
                    server_port=server_port,
                    device_name=indi_cfg["device_name"],
                )
                if not result["ok"]:
                    raise RuntimeError(
                        result.get("stderr")
                        or result.get("stdout")
                        or "INDI setting command failed"
                    )

                verified_props = sys_utils.get_indi_onstep_properties(
                    server_host=server_host,
                    server_port=server_port,
                    device_name=indi_cfg["device_name"],
                )
                verified_connection = sys_utils.parse_indi_onstep_connection_properties(
                    verified_props, device_name=indi_cfg["device_name"]
                )
                requested_connection = sys_utils.normalize_onstep_connection_config(
                    {
                        "connection_type": connection_type,
                        "serial_port": serial_port,
                        "serial_baud": serial_baud,
                        "network_host": network_host,
                        "network_port": network_port,
                    }
                )
                if not sys_utils.onstep_connection_configs_match(
                    verified_connection, requested_connection
                ):
                    raise RuntimeError(
                        "INDI connection readback does not match the requested settings"
                    )

                cfg = config.Config()
                cfg.load_config()
                cfg.set_options(
                    {
                        "onstep_connection_type": connection_type,
                        "onstep_serial_port": serial_port,
                        "onstep_serial_baud": serial_baud,
                        "onstep_network_host": network_host,
                        "onstep_network_port": network_port,
                        "mount_control_indi_host": server_host,
                        "mount_control_indi_port": server_port,
                    }
                )
                if self.mountcontrol_queue is not None:
                    self.mountcontrol_queue.put(
                        {
                            "type": "connection_config_changed",
                            "server_host": server_host,
                            "server_port": server_port,
                        }
                    )
                self.ui_queue.put("reload_config")
                return _render_indi_page(_("INDI OnStep settings applied"))
            except (RuntimeError, ValueError) as e:
                logger.warning("Could not apply INDI OnStep settings: %s", e)
                return _render_indi_page(error_message=str(e)), 400

        def _apply_indi_action(properties, success_message):
            indi_cfg = _indi_config_values()
            result = sys_utils.apply_indi_onstep_properties(
                properties,
                server_host=indi_cfg["server_host"],
                server_port=indi_cfg["server_port"],
            )
            if not result["ok"]:
                raise RuntimeError(
                    result.get("stderr")
                    or result.get("stdout")
                    or "INDI command failed"
                )
            return _render_indi_page(success_message)

        def _apply_indi_action_json(properties, success_message):
            indi_cfg = _indi_config_values()
            result = sys_utils.apply_indi_onstep_properties(
                properties,
                server_host=indi_cfg["server_host"],
                server_port=indi_cfg["server_port"],
            )
            if not result["ok"]:
                raise RuntimeError(
                    result.get("stderr")
                    or result.get("stdout")
                    or "INDI command failed"
                )
            return _indi_json_response(message=success_message)

        @app.route("/indi/restart", methods=["POST"])
        @auth_required
        def indi_restart():
            try:
                result = sys_utils.restart_indi_web_manager()
                if not result["ok"]:
                    raise RuntimeError(
                        result.get("stderr")
                        or result.get("stdout")
                        or "Could not restart INDI Web Manager"
                    )
                time.sleep(3.0)
                indi_cfg = _indi_config_values()
                connect_result = sys_utils.connect_indi_onstep_driver(
                    server_host=indi_cfg["server_host"],
                    server_port=indi_cfg["server_port"],
                    device_name=indi_cfg["device_name"],
                )
                if not connect_result["ok"]:
                    raise RuntimeError(
                        connect_result.get("stderr")
                        or connect_result.get("stdout")
                        or "Could not connect INDI OnStep driver"
                    )
                message = _("INDI server restarted and driver connected")
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(message=message)
                return _render_indi_page(message)
            except RuntimeError as e:
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(ok=False, error=str(e))
                return _render_indi_page(error_message=str(e))

        @app.route("/indi/reboot_mount", methods=["POST"])
        @auth_required
        def indi_reboot_mount():
            # The reboot takes ~60s (controller off-network ~35s plus INDI
            # restart), so it runs in the mount-control process; this request
            # only queues it. Progress shows up in the driver state card as
            # rebooting -> connected (or reboot_failed).
            try:
                if self.mountcontrol_queue is None:
                    raise RuntimeError(_("Mount-control process is not available"))
                self.mountcontrol_queue.put({"type": "reboot_mount"})
                message = _("Mount controller reboot requested")
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(message=message)
                return _render_indi_page(message)
            except RuntimeError as e:
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(ok=False, error=str(e))
                return _render_indi_page(error_message=str(e))

        @app.route("/indi/park", methods=["POST"])
        @auth_required
        def indi_park():
            action = (request.form.get("park_action") or "").strip()
            indi_cfg = _indi_config_values()
            action_map = {
                "PARK": [_onstep_property_on("TELESCOPE_PARK.PARK", indi_cfg)],
                "UNPARK": [_onstep_property_on("TELESCOPE_PARK.UNPARK", indi_cfg)],
                "SET_HOME": [_onstep_property_on("TELESCOPE_HOME.SET", indi_cfg)],
                "RETURN_HOME": [_onstep_property_on("TELESCOPE_HOME.GO", indi_cfg)],
                "SET_PARK": [
                    _onstep_property_on("TELESCOPE_PARK_OPTION.PARK_CURRENT", indi_cfg)
                ],
            }
            try:
                _require_onstepx_driver(indi_cfg)
                if action not in action_map:
                    raise ValueError("Invalid park action")
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _apply_indi_action_json(
                        action_map[action],
                        f"{action.replace('_', ' ').title()} command sent",
                    )
                return _apply_indi_action(
                    action_map[action],
                    _(f"{action.replace('_', ' ').title()} command sent"),
                )
            except (RuntimeError, ValueError) as e:
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(ok=False, error=str(e))
                return _render_indi_page(error_message=str(e))

        @app.route("/indi/slew_rate", methods=["POST"])
        @auth_required
        def indi_slew_rate():
            try:
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)
                rate = int(request.form.get("slew_rate") or "7")
                if not 0 <= rate <= 9:
                    raise ValueError("Slew rate must be between 0 and 9")
                _queue_mount_command({"type": "set_slew_rate", "rate": rate})
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(message=f"Manual speed {rate} queued")
                return _render_indi_page(_("Manual speed change queued"))
            except (RuntimeError, ValueError) as e:
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(ok=False, error=str(e))
                return _render_indi_page(error_message=str(e))

        @app.route("/indi/goto_rate", methods=["POST"])
        @auth_required
        def indi_goto_rate():
            try:
                _require_onstepx_driver(_indi_config_values())
                percent = float(request.form.get("percent", ""))
                if percent not in sys_utils.ONSTEPX_GOTO_PERCENTAGES:
                    raise ValueError(_("Invalid GoTo speed"))
                status = _mount_control_status()
                if not status.get("goto_rate") or not sys_utils.is_onstepx_device_name(
                    status.get("device")
                ):
                    raise ValueError(_("GoTo speed is unavailable"))
                _queue_mount_command(
                    {
                        "type": "set_goto_rate",
                        "percent": percent,
                        "connection_epoch": status["connection_epoch"],
                    }
                )
                return _indi_json_response(message=_("Command sent"))
            except (RuntimeError, ValueError) as e:
                return _indi_json_response(ok=False, error=str(e))

        @app.route("/indi/guide_rate", methods=["POST"])
        @auth_required
        def indi_guide_rate():
            try:
                _require_onstepx_driver(_indi_config_values())
                rate = float(request.form.get("guide_rate", ""))
                if rate not in (0.25, 0.5, 1.0):
                    raise ValueError(
                        "Fine guide speed must be 0.25, 0.5 or 1x sidereal"
                    )
                _queue_mount_command({"type": "set_guide_rate", "rate": rate})
                return _indi_json_response(message="Pulse guide speed change queued")
            except (RuntimeError, ValueError) as e:
                return _indi_json_response(ok=False, error=str(e))

        @app.route("/indi/motion", methods=["POST"])
        @auth_required
        def indi_motion():
            direction = (request.form.get("direction") or "").strip().lower()
            keepalive = request.form.get("keepalive") in {"1", "true", "yes"}
            try:
                _require_onstepx_driver(_indi_config_values())
                if direction not in {
                    "north",
                    "south",
                    "east",
                    "west",
                    "northeast",
                    "northwest",
                    "southeast",
                    "southwest",
                    "stop",
                }:
                    raise ValueError("Invalid motion command")
                if direction == "stop":
                    command = {"type": "stop_movement"}
                else:
                    command = {
                        "type": "manual_movement_keepalive"
                        if keepalive
                        else "manual_movement",
                        "direction": direction,
                        "lease_seconds": WEB_MOTION_LEASE_SECONDS,
                    }
                _queue_mount_command(command)
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(message="Motion command queued")
                return _render_indi_page(_("Motion command queued"))
            except (RuntimeError, ValueError) as e:
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(ok=False, error=str(e))
                return _render_indi_page(error_message=str(e))

        @app.route("/indi/location_time", methods=["POST"])
        @auth_required
        def indi_location_time():
            try:
                lat = float(request.form.get("latitude") or "0")
                lon = float(request.form.get("longitude") or "0")
                elev = float(request.form.get("elevation") or "0")
                if not -90 <= lat <= 90:
                    raise ValueError("Latitude must be between -90 and 90")
                if not -180 <= lon <= 180:
                    raise ValueError("Longitude must be between -180 and 180")
                utc_time = _current_pifinder_utc_datetime()
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)
                if not _start_indi_location_time_sync(
                    lat, lon, elev, utc_time, indi_cfg
                ):
                    return _render_indi_page(
                        error_message=_("Location and UTC time sync is already running")
                    )
                return _render_indi_page(
                    _("Location and UTC time sync started"),
                    # The background worker owns INDI traffic.  Do not start a
                    # second blocking property read just to render this reply.
                    onstep_props={},
                )
            except (RuntimeError, ValueError) as e:
                return _render_indi_page(error_message=str(e))

        @app.route("/indi/multipoint_align", methods=["POST"])
        @auth_required
        def indi_multipoint_align():
            try:
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)
                action = (request.form.get("align_action") or "start").strip().lower()

                if action == "start":
                    mode = (request.form.get("align_mode") or "manual").strip().lower()
                    if mode not in {"manual", "auto"}:
                        raise ValueError(_("Invalid alignment mode"))
                    points = clamp_align_points(request.form.get("align_points"))
                    star_name = (request.form.get("align_star") or "").strip()
                    if mode == "manual" and not get_align_star(star_name):
                        raise ValueError(_("Select a valid alignment star"))
                    _queue_mount_command(
                        {
                            "type": "multipoint_align_start",
                            "mode": mode,
                            "points": points,
                            "star_name": star_name if mode == "manual" else "",
                        }
                    )
                    message = _("Multi-point alignment started")
                    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                        return _indi_json_response(message=message)
                    return _render_indi_page(message)

                if action == "select_star":
                    star_name = (request.form.get("align_star") or "").strip()
                    if not get_align_star(star_name):
                        raise ValueError(_("Select a valid alignment star"))
                    _queue_mount_command(
                        {
                            "type": "multipoint_align_select_star",
                            "star_name": star_name,
                            "goto": True,
                        }
                    )
                    message = _("Alignment star GoTo requested")
                    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                        return _indi_json_response(message=message)
                    return _render_indi_page(message)

                if action == "confirm":
                    _queue_mount_command(
                        {"type": "multipoint_align_confirm", "source": "web"}
                    )
                    message = _("Alignment point confirmed")
                    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                        return _indi_json_response(message=message)
                    return _render_indi_page(message)

                if action == "cancel":
                    _queue_mount_command({"type": "multipoint_align_cancel"})
                    message = _("Multi-point alignment cancelled")
                    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                        return _indi_json_response(message=message)
                    return _render_indi_page(message)

                raise ValueError(_("Invalid alignment action"))
            except (RuntimeError, ValueError) as e:
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return _indi_json_response(ok=False, error=str(e))
                return _render_indi_page(error_message=str(e))

        limits_apply_lock = threading.Lock()

        @app.route("/indi/limits", methods=["POST"])
        @auth_required
        def indi_limits_save():
            if not limits_apply_lock.acquire(blocking=False):
                return _render_indi_page(
                    error_message=_("Mount limits are already being applied")
                ), 400
            try:
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)
                indi_limits.apply_limits(
                    request.form,
                    server_host=indi_cfg["server_host"],
                    server_port=indi_cfg["server_port"],
                    device_name=indi_cfg["device_name"],
                )
                props = _read_indi_onstep_properties(indi_cfg)
                with self._indi_properties_lock:
                    self._indi_properties_cache = dict(props)
                return _render_indi_page(
                    _("Mount limits applied and verified"), onstep_props=props
                )
            except (RuntimeError, ValueError, OSError) as exc:
                logger.warning("Could not apply INDI mount limits: %s", exc)
                return _render_indi_page(
                    error_message=str(exc),
                    onstep_props=_read_indi_onstep_properties(_indi_config_values()),
                ), 400
            finally:
                limits_apply_lock.release()

        @app.route("/indi/backlash", methods=["POST"])
        @auth_required
        def indi_backlash_save():
            try:
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)
                backlash_ra = _validate_backlash_form_value("backlash_ra")
                backlash_de = _validate_backlash_form_value("backlash_de")
                result = sys_utils.apply_indi_onstep_backlash(
                    backlash_ra,
                    backlash_de,
                    server_host=indi_cfg["server_host"],
                    server_port=indi_cfg["server_port"],
                    device_name=indi_cfg["device_name"],
                )
                if not result.get("ok"):
                    raise RuntimeError(
                        result.get("stderr")
                        or result.get("stdout")
                        or "INDI backlash command failed"
                    )
                if self.mountcontrol_queue is not None:
                    self.mountcontrol_queue.put({"type": "refresh_backlash"})
                return _render_indi_page(_("Backlash settings saved"))
            except (RuntimeError, ValueError) as e:
                return _render_indi_page(error_message=str(e))

        @app.route("/indi/backlash/auto", methods=["POST"])
        @auth_required
        def indi_backlash_auto():
            try:
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)
                mode = (request.form.get("mode") or "compass_goto_loop").strip().lower()
                if mode != "compass_goto_loop":
                    raise ValueError(_("Invalid backlash auto mode"))
                repeats_raw = request.form.get(
                    "repeats", str(WEB_BACKLASH_DEFAULT_REPEATS)
                )
                try:
                    repeats = int(repeats_raw)
                except (TypeError, ValueError):
                    raise ValueError(_("Motion test repeats must be a number"))
                if not (
                    WEB_BACKLASH_MIN_REPEATS <= repeats <= WEB_BACKLASH_MAX_REPEATS
                ):
                    raise ValueError(
                        _("Motion test repeats must be between 1 and %(max)d")
                        % {"max": WEB_BACKLASH_MAX_REPEATS}
                    )
                if self.mountcontrol_queue is None:
                    raise RuntimeError(_("Mount-control process is not available"))
                self.mountcontrol_queue.put(
                    {"type": "auto_backlash", "mode": mode, "repeats": repeats}
                )
                return _indi_json_response(message=_("Solved GoTo motion test started"))
            except (RuntimeError, ValueError) as e:
                return _indi_json_response(ok=False, error=str(e))

        @app.route("/indi/backlash/auto/continue", methods=["POST"])
        @auth_required
        def indi_backlash_auto_continue():
            try:
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)
                if self.mountcontrol_queue is None:
                    raise RuntimeError(_("Mount-control process is not available"))
                self.mountcontrol_queue.put({"type": "backlash_compass_continue"})
                return _indi_json_response(
                    message=_("Solved GoTo loop continue requested")
                )
            except (RuntimeError, ValueError) as e:
                return _indi_json_response(ok=False, error=str(e))

        @app.route("/indi/backlash/auto/stop", methods=["POST"])
        @auth_required
        def indi_backlash_auto_stop():
            try:
                indi_cfg = _indi_config_values()
                _require_onstepx_driver(indi_cfg)
                _write_backlash_stop_request()
                if self.mountcontrol_queue is not None:
                    self.mountcontrol_queue.put({"type": "backlash_compass_stop"})

                result = sys_utils.apply_indi_onstep_properties(
                    [
                        _onstep_property_on("TELESCOPE_ABORT_MOTION.ABORT", indi_cfg),
                        _onstep_property_on(
                            "TELESCOPE_TRACK_STATE.TRACK_OFF", indi_cfg
                        ),
                    ],
                    server_host=indi_cfg["server_host"],
                    server_port=indi_cfg["server_port"],
                )
                message = _("Backlash motion test stop requested")
                if not result.get("ok"):
                    logger.warning(
                        "Backlash stop requested, but immediate INDI stop failed: %s",
                        result.get("stderr") or result.get("stdout") or result,
                    )
                    message = _(
                        "Backlash stop requested; waiting for mount-control process stop"
                    )
                return _indi_json_response(message=message)
            except (RuntimeError, ValueError, OSError) as e:
                return _indi_json_response(ok=False, error=str(e))

        @app.route("/indi/reset_pointing", methods=["POST"])
        @auth_required
        def indi_reset_pointing():
            # Drop a request file the pointing coordinate service (pos_server
            # process) polls; it calls clear_state() so the fused coordinate
            # re-baselines from the best available source (solve > aligned
            # mount > IMU fallback). No shared queue exists to that process.
            try:
                _write_pointing_reset_request()
                return _indi_json_response(message=_("Pointing reset requested"))
            except OSError as e:
                return _indi_json_response(ok=False, error=str(e))

        @app.route("/logs")
        @auth_required
        def logs_page():
            return app.jinja_env.get_template("logs.html").render(title=_("Logs"))

        @app.route("/logs/stream")
        @auth_required
        def stream_logs():
            import time

            TAIL_BYTES = 100 * 1024  # serve only the last 100 KB on first load
            t0 = time.monotonic()
            try:
                position = int(request.args.get("position", 0))
                log_path = utils.log_dir / "mfnavis.log"
                if not log_path.exists():
                    log_path = (
                        utils.log_dir / "pifinder.log"
                    )  # Legacy log before first restart.
                log_file = str(log_path)

                try:
                    file_size = os.path.getsize(log_file)
                    logs_logger.debug(
                        "stream_logs: position=%d file_size=%d", position, file_size
                    )

                    # Reset when file shrank (rotation) or on first call; tail large files.
                    if position > file_size or position == 0:
                        position = max(0, file_size - TAIL_BYTES)

                    t1 = time.monotonic()
                    with open(log_file, "r") as f:
                        f.seek(position)
                        new_lines = f.readlines()
                        new_position = f.tell()
                    logs_logger.debug(
                        "stream_logs: read %d lines (%d bytes) in %.3fs",
                        len(new_lines),
                        new_position - position,
                        time.monotonic() - t1,
                    )

                    if new_position - position > 1024 * 1024:
                        logs_logger.warning(
                            "stream_logs: large response %.1f MB",
                            (new_position - position) / 1e6,
                        )

                    if new_lines:
                        return jsonify({"logs": new_lines, "position": new_position})
                    else:
                        return jsonify({"logs": [], "position": new_position})
                except FileNotFoundError:
                    logger.error(f"Log file not found: {log_file}")
                    return jsonify({"logs": [], "position": 0, "file_not_found": True})

            except Exception as e:
                logger.error(f"Error streaming logs: {e}")
                return jsonify({"logs": [], "position": position})
            finally:
                logger.debug("stream_logs: total %.3fs", time.monotonic() - t0)

        @app.route("/logs/download")
        @auth_required
        def download_logs():
            import zipfile
            import tempfile

            try:
                # Create a temporary zip file
                timestamp = timez.local_now().strftime("%Y%m%d_%H%M%S")

                with tempfile.NamedTemporaryFile(
                    delete=False, suffix=".zip"
                ) as temp_file:
                    zip_path = temp_file.name

                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
                    # Add all rotated log files from the tmpfs log dir.
                    log_dir = str(utils.log_dir)
                    for filename in sorted(os.listdir(log_dir)):
                        if (
                            filename.startswith(("mfnavis", "pifinder"))
                            and ".log" in filename
                        ):
                            file_path = os.path.join(log_dir, filename)
                            zipf.write(file_path, filename)

                # Send the zip file
                def remove_file(response):
                    try:
                        os.remove(zip_path)
                    except Exception:
                        pass
                    return response

                return send_file(
                    zip_path,
                    as_attachment=True,
                    download_name=f"logs_{timestamp}.zip",
                    mimetype="application/zip",
                )

            except Exception as e:
                logger.error(f"Error creating log zip: {e}")
                return app.jinja_env.get_template("logs.html").render(
                    title=_("Logs"), error_message=_("Error creating log archive")
                )

        @app.route("/logs/save_to_sd", methods=["POST"])
        @auth_required
        def save_logs_to_sd():
            """Copy the current tmpfs log files to the SD card.

            Logs rotate on tmpfs by default (no SD wear, lost on power-off);
            this on-demand snapshot is how a test session worth keeping is
            persisted before a reboot.
            """
            import shutil

            try:
                timestamp = timez.local_now().strftime("%Y%m%d_%H%M%S")
                target_dir = utils.saved_log_dir / f"saved_{timestamp}"
                utils.create_path(target_dir)
                copied = 0
                # App logs plus the SEP shadow CSV -- everything that lives
                # on tmpfs to spare the SD and needs an explicit snapshot.
                snapshot = (
                    sorted(utils.log_dir.glob("mfnavis*.log*"))
                    + sorted(utils.log_dir.glob("pifinder*.log*"))
                    + sorted(utils.log_dir.glob("solver_shadow_log*.csv"))
                )
                for path in snapshot:
                    shutil.copy2(path, target_dir / path.name)
                    copied += 1
                if not copied:
                    return jsonify({"ok": False, "error": _("No log files to save")})
                logger.info("Saved %d log files to %s", copied, target_dir)
                return jsonify({"ok": True, "saved": copied, "target": str(target_dir)})
            except Exception as e:
                logger.error(f"Error saving logs to SD: {e}")
                return jsonify({"ok": False, "error": str(e)})

        @app.route("/logs/configs")
        @auth_required
        def list_log_configs():
            """Return all available logconf_*.json files with display names."""
            import glob

            configs = []
            active = (
                os.path.realpath("pifinder_logconf.json")
                if os.path.exists("pifinder_logconf.json")
                else None
            )
            for path in sorted(glob.glob("logconf_*.json")):
                stem = path[len("logconf_") : -len(".json")]
                display = stem.replace("_", " ").title()
                configs.append(
                    {
                        "file": path,
                        "name": _(display),
                        "active": os.path.realpath(path) == active,
                    }
                )
            return jsonify({"configs": configs})

        @app.route("/logs/switch_config", methods=["POST"])
        @auth_required
        def switch_log_config():
            """Atomically repoint pifinder_logconf.json to the chosen config, then restart."""
            logconf_file = request.form.get("logconf_file", "").strip()
            if (
                not logconf_file
                or not logconf_file.startswith("logconf_")
                or not logconf_file.endswith(".json")
            ):
                return jsonify(
                    {"status": "error", "message": "Invalid log config file name"}
                )
            if not os.path.exists(logconf_file):
                return jsonify(
                    {
                        "status": "error",
                        "message": f"Log config file not found: {logconf_file}",
                    }
                )
            try:
                link = "pifinder_logconf.json"
                tmp = link + ".tmp"
                os.symlink(logconf_file, tmp)
                os.replace(tmp, link)
                logger.info("Switched log config to %s", logconf_file)
            except Exception as e:
                logger.error("Failed to switch log config: %s", e)
                return jsonify({"status": "error", "message": str(e)})
            return app.jinja_env.get_template("restart_pifinder.html").render(
                title=_("Restarting MFNavis")
            )

        @app.route("/logs/upload_config", methods=["POST"])
        @auth_required
        def upload_log_config():
            """Upload a new logconf_*.json file."""
            upload = request.files.get("config_file")
            if not upload:
                logger.warning("No file provided for log config upload")
                return jsonify({"status": "error", "message": "No file provided"})
            filename = upload.filename
            if not filename.startswith("logconf_") or not filename.endswith(".json"):
                logger.warning("Invalid log config file name: %s", filename)
                return jsonify(
                    {
                        "status": "error",
                        "message": "File must be named logconf_<name>.json",
                    }
                )
            if os.path.exists(filename):
                logger.warning("Log config file already exists: %s", filename)
                return jsonify(
                    {
                        "status": "error",
                        "message": f"File already exists: {filename}",
                    }
                )
            try:
                upload.save(filename)
                logger.info("Uploaded log config: %s", filename)
                return jsonify({"status": "ok", "file": filename})
            except Exception as e:
                logger.error("Failed to save uploaded log config: %s", e)
                return jsonify({"status": "error", "message": str(e)})

        @app.route("/tools/backup")
        @auth_required
        def tools_backup():
            _backup_file = sys_utils.backup_userdata()

            return send_file(
                _backup_file,
                as_attachment=True,
                download_name=f"{PRODUCT_NAME}_backup.zip",
            )

        @app.route("/tools/restore", methods=["POST"])
        @auth_required
        def tools_restore():
            sys_utils.remove_backup()
            backup_file = request.files.get("backup_file")
            if backup_file:
                backup_file.save(sys_utils.BACKUP_PATH)

                sys_utils.restore_userdata(sys_utils.BACKUP_PATH)

            return app.jinja_env.get_template("restart_pifinder.html").render(
                title=_("Restart MFNavis")
            )

        @app.route("/key_callback", methods=["POST"])
        @auth_required
        def key_callback():
            button = request.json.get("button")
            if button in self.button_dict:
                self.key_callback(self.button_dict[button])
            else:
                self.key_callback(int(button))
            return jsonify({"message": "success"})

        @app.route("/api/current-selection")
        @auth_required
        def current_selection():
            """
            Returns information about the currently active UI item for testing purposes
            """
            try:
                ui_state_data = self.shared_state.current_ui_state()
                if ui_state_data is None:
                    return jsonify({"error": "UI state not available"})

                return jsonify(ui_state_data)

            except Exception as e:
                logger.error(f"Error getting current UI state: {e}")
                return jsonify({"error": str(e)})

        @app.route("/image")
        def serve_pil_image():
            empty_img = Image.new(
                "RGB", (60, 30), color=(73, 109, 137)
            )  # create an image using PIL
            img = None
            try:
                img = self.shared_state.screen()
            except (BrokenPipeError, EOFError):
                pass

            if img is None:
                img = empty_img
            img_byte_arr = io.BytesIO()
            img.save(img_byte_arr, format="PNG")  # adjust for your image format
            img_byte_arr.seek(0)

            return send_file(img_byte_arr, mimetype="image/png")

        # # If you want to see a log of all requests for debugging, you can uncomment this:
        # @app.after_request
        # def log_request(response):
        #     logger.debug(
        #         "%s %s %s", request.method, request.path, response.status_code
        #     )
        #     return response

        try:
            from PiFinder.api_extensions import register_api_routes

            register_api_routes(app, self)
        except Exception:
            logger.exception("Failed to register API extension routes")

        try:
            from PiFinder.web_catalogs import register_catalog_routes

            register_catalog_routes(app, self)
        except Exception:
            logger.exception("Failed to register web catalog routes")

        @auth_required
        def gps_lock(lat: float = 50, lon: float = 3, altitude: float = 10):
            msg = (
                "fix",
                {
                    "lat": lat,
                    "lon": lon,
                    "altitude": altitude,
                    "error_in_m": 0,
                    "source": "WEB",
                    "lock": True,
                },
            )
            self.gps_queue.put(msg)
            logger.debug("Putting location msg on gps_queue: {msg}")

        def time_lock(time=timez.local_now()):
            msg = ("time", time)
            self.gps_queue.put(msg)
            logger.debug("Putting time msg on gps_queue: {msg}")

        # Store the app reference for running
        self.app = app

    def run(self):
        self.network.restore_saved_wifi_profiles()
        # If the MFNavis software is running as a service
        # it can grab port 80.  If not, it needs to use 8080
        try:
            waitress_serve(self.app, host="0.0.0.0", port=80)
            logger.info("Webserver started on port 80")
        except (PermissionError, OSError) as e:
            logger.debug(f"Permission denied on port 80, trying 8080. {e}")
            try:
                waitress_serve(self.app, host="0.0.0.0", port=8080)
                logger.info("Webserver started on port 8080")
            except Exception as e2:
                logger.exception(f"Failed to start server on port 8080. {e2}")
                raise
        logger.debug("Webserver is running")

    def key_callback(self, key):
        self.keyboard_queue.put(key)

    def update_gps(self):
        """Update GPS information"""
        location = self.shared_state.location()

        if location.lock is True:
            self.gps_locked = True
            self.lat = location.lat
            self.lon = location.lon
            self.altitude = location.altitude
        else:
            self.gps_locked = False
            self.lat = None
            self.lon = None
            self.altitude = None


def run_server(
    keyboard_queue,
    ui_queue,
    gps_queue,
    shared_state,
    log_queue,
    verbose=False,
    mountcontrol_queue=None,
    goto_guide_queue=None,
    camera_command_queue=None,
):
    MultiprocLogging.configurer(log_queue)
    server = Server(
        keyboard_queue,
        ui_queue,
        gps_queue,
        mountcontrol_queue,
        shared_state,
        verbose,
        goto_guide_queue=goto_guide_queue,
        camera_command_queue=camera_command_queue,
    )
    server.run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="MFNavis Flask Web Server with i18n support"
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument(
        "--port", type=int, default=8080, help="Port to run server on (default: 8080)"
    )
    parser.add_argument(
        "--host", default="0.0.0.0", help="Host to bind to (default: 0.0.0.0)"
    )

    args = parser.parse_args()

    # Setup basic logging for standalone mode
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(name)s:%(levelname)s:%(message)s",
    )

    logger.info("Starting MFNavis Server in standalone mode")

    # Create a single queue for command line testing
    test_queue: multiprocessing.Queue = multiprocessing.Queue()

    # Create server with mock components
    server = Server(
        keyboard_queue=test_queue,
        ui_queue=test_queue,
        gps_queue=test_queue,
        shared_state=MockSharedState(),
        is_debug=args.debug,
    )

    # Override the default port behavior for command line usage
    try:
        logger.info("Starting web server.")
        server.run()
    except KeyboardInterrupt:
        logger.info("Server stopped by user")
    except Exception as e:
        logger.error(f"Server failed to start: {e}")
        sys.exit(1)
