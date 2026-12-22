import time

import pytest
from web_test_utils import (
    login_to_remote,
    navigate_to_root_menu,
    press_keys,
    press_keys_and_validate,
)


# From Objects, DDR opens Settings at Quick. Display is one row below.
# Language is last on both legacy and A0, where Off After Dim adds a row.
@pytest.mark.web
def test_settings_menu_entry(driver):
    """Entering the Settings menu lands on Quick."""
    login_to_remote(driver)
    navigate_to_root_menu(driver)

    # DD = navigate to Settings in root; R = enter Settings submenu
    press_keys_and_validate(
        driver,
        "DDR",
        {
            "ui_type": "UITextMenu",
            "title": "Settings",
            "current_item": "Quick",
        },
    )

    press_keys(driver, "ZL")  # back to root


@pytest.mark.web
def test_settings_display_entry(driver):
    """Settings > Display opens the Display submenu at Theme."""
    login_to_remote(driver)
    navigate_to_root_menu(driver)

    # DDRDR = enter Display submenu
    press_keys_and_validate(
        driver,
        "DDRDR",
        {
            "ui_type": "UITextMenu",
            "title": "Display",
            "current_item": "Theme",
        },
    )

    press_keys(driver, "ZL")  # back to root


# ---------------------------------------------------------------------------
# Settings > Display > Language
# ---------------------------------------------------------------------------


@pytest.mark.web
def test_settings_language_submenu_entry(driver):
    """Settings > Display > Language opens the language selection menu."""
    login_to_remote(driver)
    navigate_to_root_menu(driver)

    # DDR = enter Settings; DR = enter Display at Theme (0)
    # DDDDDDDD = navigate to Language (index 8); R = enter Language submenu
    press_keys_and_validate(
        driver,
        "DDRDRDDDDDDDDR",
        {
            "ui_type": "UITextMenu",
            "title": "Language",
        },
    )

    press_keys(driver, "ZL")  # back to root


@pytest.mark.web
def test_settings_language_has_english_default(driver):
    """The Language menu shows English as the first (default) entry."""
    login_to_remote(driver)
    navigate_to_root_menu(driver)

    # Navigate to Language submenu
    press_keys_and_validate(
        driver,
        "DDRDRDDDDDDDDR",
        {
            "ui_type": "UITextMenu",
            "title": "Language",
        },
    )

    # Navigate to top of the list (many UPs to guarantee we are at index 0)
    # and verify current_item contains "en" or "English"
    result = press_keys_and_validate(
        driver,
        "UUUUUU",  # wrap to top – Language menu has 5 items, 5+ UPs → index 0
        {
            "ui_type": "UITextMenu",
            "title": "Language",
        },
    )

    # The first language entry should represent English.
    # The exact label depends on the translation config (e.g. "Language: en").
    first_item = result.get("current_item", "")
    assert (
        "en" in first_item.lower() or "english" in first_item.lower()
    ), f"Expected first Language entry to be English, got: {first_item!r}"

    press_keys(driver, "ZL")  # back to root


@pytest.mark.web
def test_settings_language_select_german_and_restore(driver):
    """Select German language and immediately restore English."""
    login_to_remote(driver)
    navigate_to_root_menu(driver)

    # Navigate to Language submenu
    press_keys_and_validate(
        driver,
        "DDRDRDDDDDDDDR",
        {"ui_type": "UITextMenu", "title": "Language"},
    )

    # Navigate to top (English = index 0), then D to German (index 1), select
    press_keys_and_validate(
        driver,
        "UUUUUUDR",  # wrap to top, D = German (index 1), R = select
        {},  # state after select is implementation-defined; just validate 200 OK
    )
    time.sleep(0.5)  # wait for language change to take effect

    # Restore English: navigate back to Language submenu and select English (index 0)
    press_keys_and_validate(
        driver,
        "UUUUUUR",  # wrap to top (English), R = select
        {},
    )

    press_keys(driver, "ZL")  # back to root
