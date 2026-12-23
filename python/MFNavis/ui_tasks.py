"""Main-loop jobs for the board UI. Workers never access the display or menu."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
import json
import logging
import pickle
import time
from typing import Any
import uuid

from PIL import ImageOps

from PiFinder import utils
from PiFinder.config import Config
from PiFinder.image_util import subtract_background

logger = logging.getLogger(__name__)

# Only settings consumed directly from this UI instance. Settings that restart
# services or require another process to reload the file must commit first.
UI_OPTIONS = {
    "display_brightness",
    "display_theme",
    "soft_ir_cut",
    "keypad_brightness",
    "sleep_timeout",
    "screen_off_timeout",
    "keyboard_mapping",
    "joystick_mapping",
    "menu_anim_speed",
    "text_scroll_speed",
    "search_input_method",
    "pushto_az_arrows",
    "image_nsew",
    "image_bbox",
    "chart_coord_sys",
    "chart_reticle",
    "chart_eyepiece_fov",
    "chart_constellations",
    "chart_dso",
    "chart_radec",
    "chart_center_object",
    "camera_exp",
}
SAVE_DELAY = 5.0


class UIConfig(Config):
    """Overlay pending edits on disk reads, including after external reloads."""

    def __init__(self):
        self._pending: dict[str, Any] = {}
        self._saving: dict[str, Any] = {}
        self._save: Future | None = None
        self._due = 0.0
        self._pool: ThreadPoolExecutor | None = None
        super().__init__()

    def enable_deferred_saves(self, pool: ThreadPoolExecutor):
        self._pool = pool

    @property
    def deferred_saves(self):
        return self._pool is not None

    def get_option(self, option, default=None):
        if option in self._pending:
            return deepcopy(self._pending[option])
        if option in self._saving:
            return deepcopy(self._saving[option])
        return super().get_option(option, default)

    def set_option(self, option, value):
        if self._pool is None or not (
            option in UI_OPTIONS or option.startswith("filter.")
        ):
            return super().set_option(option, value)
        if self.get_option(option) != value:
            self._pending[option] = deepcopy(value)
            self._due = time.monotonic() + SAVE_DELAY

    @staticmethod
    def _commit(batch):
        # Separate Config instance: merge into the latest file under its usual
        # process lock, preserving FRAM verification and atomic publication.
        Config().set_options(batch)

    def _finish_save(self):
        if self._save is None:
            return True
        try:
            self._save.result()
        except Exception:
            logger.exception("UI settings save failed, retaining pending changes")
            self._pending = self._saving | self._pending
            self._due = time.monotonic() + SAVE_DELAY
            return False
        finally:
            self._save = None
            self._last_stamp_check = 0.0
            self._saving = {}
        return True

    def poll_saves(self):
        """Never wait on disk, FRAM or the cross-process write lock here."""
        if self._save is not None:
            if not self._save.done():
                return True
            if not self._finish_save():
                return False
        if self._pending and self._pool and time.monotonic() >= self._due:
            self._saving, self._pending = self._pending, {}
            self._save = self._pool.submit(self._commit, self._saving)
        return True

    def flush_saves(self):
        """Finish in-flight edits before exit or an explicit settings transaction."""
        self._finish_save()
        if self._pending:
            self._commit(self._pending)
            self._pending.clear()
            self._last_stamp_check = 0.0


def _save_snapshot(uid, image, debug):
    path = utils.debug_dump_dir
    image.save(path / f"{uid}_raw.png")
    corrected = ImageOps.autocontrast(subtract_background(image).convert("RGB"))
    corrected.save(path / f"{uid}_sub.png")
    if debug is not None:
        screen, solution, location, dt, ui_state = debug
        screen.save(path / f"{uid}_screenshot.png")
        (path / f"{uid}_solution.dbg").write_text(str(solution))
        (path / f"{uid}_location.dgb").write_text(str(location))
        if dt is not None:
            (path / f"{uid}_datetime.json").write_text(json.dumps(dt.isoformat()))
        (path / f"{uid}_uistate.pkl").write_bytes(ui_state)
    logger.info("Saved snapshot %s", uid)


class SnapshotJobs:
    """One request at a time. The vibration countdown never sleeps the UI."""

    def __init__(self, pool):
        self.pool = pool
        self.due = None
        self.future = None
        self.debug = False
        self.notice = ""

    def request(self, menu, *, debug=False, screen_only=False):
        if self.future is not None or self.due is not None:
            menu.message("Saving...", 0.5)
            return
        if screen_only:
            screen = menu.shared_state.screen().copy()
            path = menu.screenshot_path()
            self.future = self.pool.submit(screen.save, path)
            self.notice = "Screen Saved"
            return
        self.debug = debug
        self.due = time.monotonic() + 2.0
        self.notice = "Debug Info Saved" if debug else "Image Saved"
        menu.message("Saving in 2s", 2)

    def poll(self, menu, camera_image, shared_state, ui_state):
        try:
            if self.future is not None and self.future.done():
                future, self.future = self.future, None
                future.result()
                if not menu.overlay_active:
                    menu.message(self.notice, 1)
            if self.due is None or time.monotonic() < self.due:
                return
            self.due = None
            # Copy the frame and matching metadata before handing off to the
            # encoder. No worker should touch mutable menu or hardware objects.
            image = camera_image.copy()
            debug = None
            if self.debug:
                debug = (
                    menu.stack[-1].screen.copy(),
                    shared_state.solution(),
                    shared_state.location(),
                    shared_state.datetime(),
                    pickle.dumps(ui_state),
                )
            uid = str(uuid.uuid4()).split("-")[0]
            self.future = self.pool.submit(_save_snapshot, uid, image, debug)
        except Exception:
            logger.exception("Snapshot failed")
            menu.message("Save failed", 2)
