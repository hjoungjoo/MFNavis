from typing import Optional

from PiFinder.state import SharedStateObj
import time


_TARGET_PERIOD = 1.0 / 30.0
_last_wake: Optional[float] = None


def observation_cycle(shared_state):
    """Legacy workers use the original delay. A0 workers park only when idle."""
    work = getattr(shared_state, "power_work", lambda: None)()
    if not isinstance(work, tuple):
        sleep_for_framerate(shared_state)
        return False, None
    idle, epoch = work
    if idle:
        time.sleep(0.1)
    else:
        sleep_for_framerate(shared_state, ui=True)
    return idle, epoch


def sleep_for_framerate(
    shared_state: SharedStateObj, limit_framerate=True, *, ui=False
) -> bool:
    global _last_wake

    if not ui and shared_state.power_state() <= 0:
        time.sleep(0.5)
        _last_wake = time.monotonic()
        return True

    if limit_framerate and _last_wake is not None:
        remaining = _TARGET_PERIOD - (time.monotonic() - _last_wake)
        if remaining > 0:
            time.sleep(remaining)

    _last_wake = time.monotonic()
    return False
