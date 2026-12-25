"""A0 failure-only temporal recovery. Old RAWs are evidence, never new poses."""

from collections import deque
import logging
import math
import threading
import time

from PiFinder.latest_frame_worker import LatestFrameWorker

logger = logging.getLogger("Solver.Recovery")
MAX_GAP = 15.0  # same as SepShadowRunner's exposure gap
WINDOW = 5


def verified_recovery(solution, stamp):
    epoch = (solution or {}).get("_epoch") or {}
    return (
        epoch.get("method") == "latest_raw"
        and epoch.get("last_end") == stamp
        and 0 <= time.time() - stamp <= 12.0
    )


class FailureRecovery:
    """Prime two failed frames off the solver thread, then add the live RAW.

    The solver owns materialized RAW copies, not camera ring descriptors. Only
    the worker touches its clone until poll() reports completion of both adds.
    A reset retires the clone, including any task still computing an old field.
    """

    def __init__(self):
        self.worker = self.clone = self.owner = None
        self.retired = threading.Event()
        self.retired.set()
        self.frames = deque(maxlen=WINDOW)
        self.next_reference = 0.0
        self.reset()

    def reset(self):
        if self.worker is not None:
            # A running add cannot be interrupted. Its cleanup signals when a
            # new window may start; rapid field changes cannot stack workers.
            self.worker.close(wait=False)
            self.worker = self.clone = None
        if self.owner is not None:
            self.owner.reset_preprocessor("recovery_reset")
        self.owner = None
        self.key = None
        self.frames.clear()
        self.failures = self.prepared = self.attempts = 0
        self.raw_successes = 0
        self.retry_at = 0.0
        self.state = "normal"

    def status(self):
        return dict(
            state=self.state,
            failures=self.failures,
            backups=len(self.frames),
            prepared=self.prepared,
            attempts=self.attempts,
            retry_in_s=round(max(0, self.retry_at - time.monotonic()), 2),
        )

    def defer_retry(self, now, last_attempt, activity, priority):
        # An empty indoor field must not saturate a core indefinitely. Never
        # delay active motion, guide recovery, alignment or capture requests.
        return (
            self.failures >= WINDOW
            and not priority
            and not activity.get("guide")
            and not activity.get("motion")
            and not set(activity.get("reasons", ()))
            - {"remote", "disabled", "activity", "local", "livecam"}
            and last_attempt is not None
            and 0 <= now - last_attempt < 1.0
        )

    def reference_due(self, now):
        # ROI needs a periodic independent catalog refresh within its 30 s
        # lifetime. Stay inside the 15 s accumulator window, even at 2 s cadence.
        if now < self.next_reference:
            return False
        self.next_reference = now + 8
        return True

    def _prepare(self, runner):
        clone = runner.preprocessing_clone()
        self.clone = clone
        fingerprint, mode = self.key

        def prepare(item):
            stamp, frame_id, frame = item
            clone.preprocess_frame(
                frame,
                fingerprint=fingerprint,
                frame_id=frame_id,
                exposure_end=stamp,
                field_mode=mode,
                prepare_only=True,
            )
            return clone.preprocess_status()["frame_count"]

        def retire():
            try:
                clone.close_preprocessor("retired")
            finally:
                self.retired.set()

        self.retired.clear()
        self.worker = LatestFrameWorker(
            prepare,
            thread_name="mfds-prepare",
            on_close=retire,
        )

    def failed(self, runner, frame, metadata, fingerprint, mode):
        """Return True only when the caller should process this exact frame."""
        self.raw_successes = 0
        if self.worker is None and self.owner is None and not self.retired.is_set():
            self.state = "retiring"
            return False
        stamp = float(metadata.get("exposure_end") or 0)
        frame_id = metadata.get("frame_id")
        if (
            metadata.get("synthetic")
            or frame_id is None
            or not math.isfinite(stamp)
            or stamp <= 0
            or mode not in ("fixed", "tracking")
            or frame is None
            or frame.ndim != 2
            or not frame.size
            or frame.dtype != "uint16"
        ):
            self.reset()
            self.state = "single_frame"
            return False
        key = (fingerprint, mode)
        if key != self.key or (self.frames and stamp - self.frames[-1][0] > MAX_GAP):
            self.reset()
            if not self.retired.is_set():
                self.state = "retiring"
                return False
            self.key = key
        if self.frames and (
            stamp <= self.frames[-1][0] or any(f[1] == frame_id for f in self.frames)
        ):
            return False
        item = (stamp, frame_id, frame)
        self.frames.append(item)
        self.failures += 1
        if self.owner is None:
            if self.worker is None:
                self._prepare(runner)
            if self.failures <= 2:
                self.worker.offer(item)
            result = self.worker.poll()
            if result is not None:
                if result.error is not None or result.value != self.prepared + 1:
                    logger.warning(
                        "Discarded MFDS backup window: %s",
                        result.error or "invalid frame count",
                    )
                    self.reset()
                    return False
                self.prepared = result.value
            if self.failures < 3 or self.prepared < 2:
                self.state = "preparing"
                return False
            # Both jobs are finished and no work is queued. Transfer the
            # *accumulator*, not an old solve or a synthesized image.
            runner.swap_preprocessor(self.clone)
            self.worker.close(wait=False)
            self.worker = self.clone = None
            self.owner = runner
        if time.monotonic() < self.retry_at:
            self.state = "backoff"
            return False
        self.attempts += 1
        self.state = "recovering"
        return True

    def finish(self, accepted, *, confirming=False, raw_solved=False):
        # In bright fields isolated RAW matches can repeatedly cancel both
        # background additions before a stack is ready. Keep only unfinished
        # preparations across one published RAW. Never add a matched frame.
        if self.worker is not None and raw_solved:
            self.raw_successes = self.raw_successes + 1 if accepted else 0
            if self.raw_successes < 2:
                return
        if accepted:
            self.reset()
        elif self.state == "recovering" and not confirming and self.failures >= WINDOW:
            # Bound expensive retries even when processing itself takes seconds.
            self.retry_at = time.monotonic() + min(8, 2 * self.attempts)
