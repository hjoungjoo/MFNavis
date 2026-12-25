"""MFNavis_A0 matrix events, independent of GPIO and the legacy keypad.

Each switch has its own identity so USB keyboard bindings cannot accidentally
assign a function to a reserved A0 key. Defaults remain separate from bindings.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from multiprocessing import Value

from PiFinder.keyboard_interface import KeyboardInterface as K


@dataclass(frozen=True)
class Key:
    identifier: str
    label: str
    code: int
    number: int | None = None
    release: int = 0
    alt: int = 0
    long: int = 0
    repeat: bool = False


KEYS = {
    "SW1_UP": Key("A0_SW1_UP", "L Up", 9),
    "SW1_DOWN": Key("A0_SW1_DOWN", "L Down", 3),
    "SW1_LEFT": Key("A0_SW1_LEFT", "L Left", 5),
    "SW1_RIGHT": Key("A0_SW1_RIGHT", "L Right", 7),
    "SW1_CENTER": Key("A0_SW1_CENTER", "L Center", 6),
    "SW2_UP": Key("A0_SW2_UP", "R Up", 103, release=K.UP, alt=K.ALT_UP, repeat=True),
    "SW2_DOWN": Key(
        "A0_SW2_DOWN", "R Down", 108, release=K.DOWN, alt=K.ALT_DOWN, repeat=True
    ),
    "SW2_LEFT": Key(
        "A0_SW2_LEFT", "R Left", 105, release=K.LEFT, alt=K.ALT_LEFT, long=K.LNG_LEFT
    ),
    "SW2_RIGHT": Key(
        "A0_SW2_RIGHT",
        "R Right",
        106,
        release=K.RIGHT,
        alt=K.ALT_RIGHT,
        long=K.LNG_RIGHT,
    ),
    # BTN_0 is a raw identity only; the center has no Enter/UI default.
    "SW2_CENTER": Key("A0_SW2_CENTER", "R Center (reserved)", 256),
    "SW3": Key("A0_SW3", "SW3: Keypad mode", 373),  # Linux KEY_MODE
    "SW4": Key("A0_SW4", "SW4: 1", 2, number=1),
    "SW5": Key("A0_SW5", "SW5: 4", 5, number=4),
    "SW6": Key("A0_SW6", "SW6: 7", 8, number=7),
    "SW7": Key("A0_SW7", "SW7: 0", 11, number=0, alt=K.ALT_0),
    "SW8": Key("A0_SW8", "SW8: 2", 3, number=2),
    "SW9": Key("A0_SW9", "SW9: 5", 6, number=5),
    "SW10": Key("A0_SW10", "SW10: 8", 9, number=8),
    "SW11": Key("A0_SW11", "SW11: Square", 28, release=K.SQUARE, long=K.LNG_SQUARE),
    "SW12": Key("A0_SW12", "SW12: 3 / -", 4, number=3),
    "SW13": Key("A0_SW13", "SW13: 6 / +", 7, number=6),
    "SW14": Key("A0_SW14", "SW14: 9", 10, number=9),
}
NAVIGATION_IDS = frozenset(
    KEYS[name].identifier
    for name in ("SW2_UP", "SW2_DOWN", "SW2_LEFT", "SW2_RIGHT", "SW3", "SW11")
)
LEFT_ID = KEYS["SW2_LEFT"].identifier
MATRIX_COLUMNS = 5
MODE = 2  # SW3 at ROW0 / COL2
SQUARE = 4  # SW11 at ROW0 / COL4
_FUNCTION_KEYS = {
    key.identifier: Key(f"A0_F{key.number}", f"F{key.number}", key.code)
    for key in (KEYS[f"SW{n}"] for n in (7, 4, 8, 5, 9, 6, 10, 14))
}
# Physical order, top to bottom. Legends are not USB key codes.
FUNCTION_LABELS = {
    f"A0_F{digit}": f"{legend} (F{digit})"
    for digit, legend in zip("78945120", "A<>BGCSX")
}
# The L stick needs an axis swap and a reversal of the resulting horizontal axis.
# Keep raw contact IDs stable for Test Keys and explicit user bindings.
LEFT_JOG = {
    KEYS["SW1_UP"].identifier: "mount_left",
    KEYS["SW1_DOWN"].identifier: "mount_right",
    KEYS["SW1_LEFT"].identifier: "mount_down",
    KEYS["SW1_RIGHT"].identifier: "mount_up",
}
KEY_LABELS = {key.identifier: key.label for key in KEYS.values()} | FUNCTION_LABELS
_DEFAULT_MODE_KEYS = {
    **_FUNCTION_KEYS,
    KEYS["SW12"].identifier: replace(
        KEYS["SW12"], number=None, release=K.MINUS, alt=K.ALT_MINUS
    ),
    KEYS["SW13"].identifier: replace(
        KEYS["SW13"], number=None, release=K.PLUS, alt=K.ALT_PLUS
    ),
}
# Measured on the assembled A0 board: D=up, C=left, E=right, A=center, B=down.
JOYSTICK_ROWS = {"UP": 4, "LEFT": 2, "RIGHT": 1, "CENTER": 3, "DOWN": 0}


def matrix_keys(joystick_rows: dict[str, int] = JOYSTICK_ROWS) -> dict[int, Key]:
    """Build the 5 x 5 matrix for both joysticks and the 4 x 3 keypad."""
    if set(joystick_rows) != {"UP", "DOWN", "LEFT", "RIGHT", "CENTER"} or set(
        joystick_rows.values()
    ) != set(range(5)):
        raise ValueError("Joystick directions must identify each of the five rows")
    result = {
        row * MATRIX_COLUMNS + col: KEYS[f"SW{first_switch + row}"]
        for col, first_switch in enumerate((3, 7, 11), start=2)
        for row in range(4)
    }
    for direction, row in joystick_rows.items():
        for col in (0, 1):
            result[row * MATRIX_COLUMNS + col] = KEYS[f"SW{col + 1}_{direction}"]
    return result


class A0Keypad:
    DEBOUNCE_SECONDS = 0.025
    HOLD_SECONDS = 1.0
    REPEAT_SECONDS = 0.08

    def __init__(self, keys: dict[int, Key], mode=None):
        self.keys = keys
        # The UI can switch the hardware decoder before the next matrix scan.
        self._mode = mode if mode is not None else Value("b", False)
        self._candidates: set[int] = set()
        self._changed: dict[int, float] = {}
        self._pressed: dict[int, tuple[float, Key]] = {}
        self._alt: set[int] = set()
        self._held: set[int] = set()
        self._repeated: dict[int, float] = {}
        self._square_used = False

    @property
    def numeric_mode(self) -> bool:
        return bool(self._mode.value)

    def _event(
        self, index: int, key: Key, pressed: bool, keycode=0, *, repeat=False
    ) -> dict:
        # Keep the existing event protocol and remapping UI, with A0 identities.
        from PiFinder.keyboard_mapping import make_event

        event = make_event(key.code, pressed, keycode, repeat=repeat)
        event.update(key_id=key.identifier, source="MFNavis_A0", matrix_index=index)
        return event

    def update(self, raw: set[int], now: float) -> list[dict]:
        """Consume one complete scan; debounce edges and retain true releases."""
        raw = raw.intersection(self.keys)
        for index in raw ^ self._candidates:
            self._changed[index] = now
        self._candidates = set(raw)
        stable = {
            index
            for index in self.keys
            if now - self._changed.get(index, now) >= self.DEBOUNCE_SECONDS
        }
        released = (self._pressed.keys() - raw) & stable
        added = (raw - self._pressed.keys()) & stable
        events = []
        # Other keys release before Square so simultaneous release preserves
        # a chord. Square presses first, independent of matrix scan order.
        for index in sorted(released, key=lambda i: i == SQUARE):
            _, key = self._pressed[index]
            if index in self._alt:
                keycode = key.alt
            elif index in self._held or (index == SQUARE and self._square_used):
                keycode = 0
            elif key.number is not None:
                keycode = K.number_release_key(key.number)
            else:
                keycode = key.release
            events.append(self._event(index, key, False, keycode))
            del self._pressed[index]
            self._alt.discard(index)
            self._held.discard(index)
            self._repeated.pop(index, None)
        if added:
            # All presses in a single scan use the same mode, even if the UI
            # changes pages while we build the events.
            with self._mode.get_lock():
                if MODE in added:
                    self._mode.value = not self.numeric_mode
                numeric = self.numeric_mode
        for index in sorted(added, key=lambda i: i != SQUARE):
            key = self.keys[index]
            if not numeric:
                key = _DEFAULT_MODE_KEYS.get(key.identifier, key)
            # Once pressed, the key keeps its action even across a mode change.
            self._pressed[index] = (now, key)
            if index == SQUARE:
                self._square_used = False
            if SQUARE in self._pressed and key.alt:
                self._alt.add(index)
                self._square_used = True
            keycode = (
                K.number_press_key(key.number)
                if key.number is not None and index not in self._alt
                else 0
            )
            event = self._event(index, key, True, keycode)
            if index == MODE:
                event["numeric_mode"] = numeric
            events.append(event)
        for index, (started, key) in self._pressed.items():
            if (
                index not in raw
                or index in self._alt
                or now - started < self.HOLD_SECONDS
                or (index == SQUARE and self._square_used)
            ):
                continue
            if (
                key.repeat
                and now - self._repeated.get(index, started) >= self.REPEAT_SECONDS
            ):
                events.append(self._event(index, key, True, key.release, repeat=True))
                self._repeated[index] = now
                self._held.add(index)
            elif key.long and index not in self._held:
                events.append(self._event(index, key, True, key.long, repeat=True))
                self._held.add(index)
        return events
