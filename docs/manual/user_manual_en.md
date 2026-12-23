# MFNavis User Manual LCD and Web

**Draft user manual · December 22, 2026**

MFNavis identifies stars in camera images to show where your telescope is pointing and guide you toward an observing target. This manual explains how to prepare for observing, find objects, and change settings using the LCD, keypad, and web interface. A connected INDI mount also supports automatic and manual movement. **INDI MOUNT connection and detailed settings are available on the web server's INDI page.** See [chapter 14](#chapter-14) for connecting to the web interface and using each page.

Tables, instructions, and menu paths use **official English menu names**, such as Start, Focus, and Set Filters. For the screens shown here, select English under `Settings → Display → Language` on the LCD and use the web language selector separately. The menu diagrams explain menu relationships. LCD captures show the current English UI at 128×128 resolution; location, time, measurements, and mount status are examples for the procedures. Actual text size and layout depend on your device. INDI menus appear **only when Mount Control is enabled**.

## 1 Quick start for your first observing session

Follow these steps for your first session. **Plate solving** identifies the stars in a camera image to determine the current pointing direction. **Alignment** matches the camera's reference direction to the center of your eyepiece view.

![From observing preparation to shutdown](assets/quick_start.png)

1. **Focus the camera:** Open `Start → Focus`. Adjust the MFNavis camera lens while viewing a bright star, looking for the position with a smaller HFD value. This adjustment is for the camera lens.
2. **Check location and time:** Open `Start → GPS Status` and check that a location is available. If GPS is unavailable, use `Tools → Place & Time` to enter your location first, then the time and date.
3. **Align the observing center:** Center a bright star in the telescope eyepiece and open `Start → Align`. Press `□` to start star selection, use the direction keys to select the same star, then press `□` again.
4. **Choose an object:** Open `Objects → By Catalog → Messier`. Select an object with `↑ / ↓` and press `→` to open its details.
5. **Find the object:** Move the telescope using the direction indicators and remaining angle in the details screen. For automatic movement, check the mount connection first, then press `G` in function mode or `5` in number mode in object details. After GoTo completes and the mount tracks the selected object, a rectangular border appears around the Push view.
6. **Log the observation:** From object details, press `→` to open LOG and enter your ratings. Select the save entry and press `→` to save.
7. **Shut down:** Select `Tools → Power → Shutdown → Confirm`. Wait for shutdown to finish before switching off power.

**If you lose your place in the menus:** Hold `←` to return to the top-level MFNavis menu.

## 2 The menu structure at a glance

There are six top-level menus. Use **Start** before observing, **Chart and Objects** to find objects, **Settings** for display and device settings, and **Tools** to check status and shut down.

![MFNavis main menu · the selected entry is centered](assets/lcd/en/main_menu.png)

![Top-level MFNavis menus and their immediate children](assets/menu_overview.png)

| Menu | Purpose | Typical first-use path |
|---|---|---|
| Start | Focus, align camera and eyepiece centers, check GPS, connect INDI | Start → Focus |
| Chart | Show the sky chart for the current pointing direction | Chart |
| Objects | Object catalogs, search, observing lists, and filters | Objects → By Catalog → Messier |
| SQM | Measure the brightness of the sky seen by the camera | SQM |
| Settings | Display, camera, communications, INDI, and hardware settings | Settings → Quick |
| Tools | Status, equipment, place and time, polar alignment, diagnostics, system and power | Tools → Status |

**Reading a path:** `Objects → By Catalog → Messier` means select Objects and press `→`, select By Catalog and press `→`, then select Messier and press `→`. Follow menu names even if their positions change.

## 3 Common controls

### 3.1 Buttons and press types

**MFNavis A0 default controls.** The unit starts in function mode. Press `M` to switch between function and number modes. On `G5`, for example, the first symbol is the function and the second is the digit. `M` and `□` (Square) work in both modes.

**Automatic number mode** applies to Align (Day), catalog object lists, name searches, and fields for text, coordinates, location, date and time. Press `M` to use function keys on that screen. For example, in Align (Day), press `M` to adjust exposure with `+/-`, then press `M` again to select a quadrant. Leaving the input screens restores the previous mode.

**L joystick** moves a connected mount when Mount Control is enabled. Hold up, down, left or right for north, south, west or east. Release to stop manual motion. **R joystick** controls the screen. Arrows in the instructions refer to R. Both center presses are unassigned by default. Hold for one second for a long press.

![Keypad layout and L and R joystick controls](assets/common_keys.png)

| Button | Action in list menus | Other screens |
|---|---|---|
| ↑ / ↓ | Select previous / next entry | Adjust exposure in Focus; select stars or reference points during alignment |
| → | Open an entry, select a value, or execute a command | Advance or confirm in entry screens; open the observation log from object details |
| ← | Go back one level | May move to a previous field or move a reference point during entry or alignment |
| Hold ← | Return to the top-level menu | Check the screen's cancellation procedure if a task is in progress |
| Hold → | Open the most recent object | Requires a recent object. Disabled in object details |
| Short press □ | Depends on the active screen | Switch views or start / confirm alignment. Use → to select ordinary menu entries |
| Hold □ | Open / close the current screen's quick menu | Available on screens with a quick menu |
| Function + / − | Adjust the current view | Zoom, scroll through text or adjust values |
| Function □ with + / − | Brighten / dim OLED | The last value, e.g. `OLED 120/255`, appears for 1.5 seconds or until the next key |
| Number □ + 0 | Save the LCD screen | Check the mode first. Function X stops all motion |
| Both modes □ + ← / → | Save a camera frame after two seconds | → also saves debug data |

**Default function keys**

| Key | Action |
|---|---|
| `A` | Temporarily align MFNavis with or without a mount, in any GoTo mode. Use the selected object in details or the active GoTo or tracking target elsewhere. With no target the key dims and alignment is unavailable. The optical alignment saved in Start → Align stays unchanged. |
| `<` / `>` | Decrease / increase manual mount speed by one step |
| `G` | GoTo the center object or field center in Chart, or the selected object in details |
| `C` | Cycle Off → INDI Mount → MFNavis → Off for this session. Restart to use the saved setting |
| `X` | Stop movement and tracking and clear GoTo and fine correction targets |
| `B` / `S` | Unassigned |

**Reading the LEDs.** In function mode, unassigned keys are off. Unavailable keys use 20% brightness and available keys use 100%. Even if `+ / −` are dim in a menu, hold `□` with them to adjust OLED brightness. With mount control disabled or the mount disconnected, `< > G X` stay dim. `A` is independent of the mount connection. With a working connection, `G` blinks and `X` lights during GoTo and tracking.

**Number mode** lights the mode indicator and all 12 buttons. All buttons use the same brightness for the current sleep stage unless keypad lighting is off.

### 3.2 Selecting and saving

**Single-choice menus:** Choose a value with `↑ / ↓`, then press `→`. Check the selected-value indicator. Settings apply when selected; some menus return to the previous screen or restart MFNavis afterward. Pressing `←` does not restore the previous value.

Brightness, sleep settings and key assignments take effect immediately on the unit. Changes are saved five seconds after the last edit or on normal shutdown. A power cut before saving can lose the latest changes.

**Multiple-choice menus:** In filter menus Catalogs and Type, each `→` press toggles the selected entry. Choose all the entries you need, then leave with `←`. Select All and Select None select or clear all entries in the current list.

**Commands with confirmation:** Select Confirm and press `→` to execute, or select Cancel to return. Some commands execute without a confirmation screen. In INDI INIT, selecting a command and pressing `→` sends it immediately.

### 3.3 Quick menus and help

Hold `□` to open the quick menu for the current screen. Press the direction shown beside the function you want. When a quick submenu is open, a short `□` press closes one level; holding it closes the entire quick menu.

![MFNavis quick menu · choose a function with its direction key](assets/lcd/en/quick_menu.png)

On screens with help, select **HELP** at the top of the quick menu. Use `↑ / ↓` to change help pages and `←`, `→`, or `□` to close help. Help availability depends on the screen.

### 3.4 Check the active screen before using number keys

Number keys have different roles on different screens: object-number search in catalogs, numeric entry in forms, and movement in mount-control screens.

On the unit, `7, 9, 1, 3` have no mount shortcuts for Sync, speed or GoTo mode. Search, data entry and screen-specific choices such as Multi Align still use digits.

| Current screen | Meaning of 0 | Meaning of □ |
|---|---|---|
| Chart | Stop movement and tracking | Restore default field of view |
| Objects → selected object · object details | Stop mount movement, tracking, and Guide Setup corrections | Cycle object views |
| Start → INDI → Guide | Toggle Guide Correction | Sync the mount to the current pointing direction |
| Start → Align, during star selection | Cancel selection | Request alignment with the selected star |
| Start → Align (Day) | Cancel / exit without saving | Start or save alignment |
| Settings → Mount & GoTo → Multi Align, during adjustment | Cancel / exit multi-point alignment | Confirm the current alignment point |
| SQM → quick menu CALIB → SQM Calibration | Cancel or skip sky frames, depending on the step | Advance / finish |

**In Guide, 0 does not stop all mount activity.** Releasing a manual direction key stops that movement. In object details, `0` also stops tracking.

Use function `X` to stop across screens. Test Keys and assignment capture take priority during key setup.

## 4 Preparing to observe with Start

![Start menu structure](assets/start_menu.png)

### 4.1 Focus: camera focus

**Path:** `Start → Focus` · **Before you start:** Remove the lens cap and point the camera toward a star field.

![Focus · Image view](assets/lcd/en/focus_image.png)
![Focus · Stars view](assets/lcd/en/focus_stars.png)
![Focus · Single view](assets/lcd/en/focus_single.png)
![Focus · Stats and HFD](assets/lcd/en/focus_stats.png)

1. Short-press `□` to cycle through Image, Stars, Single, and Stats views. Use Stars to examine several stars and Single to enlarge one star.
2. If stars are hard to see, press `↑` to increase exposure. If the image is too bright or stars spread out, press `↓` to reduce exposure.
3. In Image, Stars, and Single views, use `+ / −` to change zoom.
4. Adjust the camera lens in small steps. With the same star, find the position where HFD decreases and the star image becomes compact. HFD measures how widely the star's light is spread.
5. Leave with `←`. Exposure stays fixed while in Focus; leaving restores the exposure setting used before entry.

To change gain, select `hold □ → right Gain` in the quick menu. Adjust exposure directly with `↑ / ↓` in Focus.

**Check the result:** Stars should look small and sharp, with a stable HFD. Focus the telescope eyepiece separately.

### 4.2 Align: align the observing center at night

**Path:** `Start → Align` · **Before you start:** Plate solving must be working. Center a bright star in the telescope eyepiece.

![Align · before pressing □](assets/lcd/en/align_start.png)
![Align · choose a star with direction keys](assets/lcd/en/align_select.png)
![Align · star selected: □ save / 0 cancel](assets/lcd/en/align_selected.png)

1. Press `□` to start star selection.
2. Use the direction keys to select the same star that is centered in the eyepiece. Use `+ / −` to zoom the chart.
3. Press `□` again to request alignment.
4. Look for Aligned! or Alignment requested. A request message alone does not guarantee completion; check the pointing display afterward.
5. After star-selection mode ends, leave with `←`.

During star selection, `←` selects a star to the left. Press `0` to cancel selection. Press `1` to reset the alignment point to the camera center.

**Check the result:** Center another bright object in the eyepiece and check that the guidance center matches your actual observing center. This procedure aligns camera and eyepiece centers. INDI mount multi-point alignment is covered in chapter 9.

### 4.3 Align (Day): align the observing center in daylight

**Path:** `Start → Align (Day)` · **Before you start:** Center a distant, easily recognized terrestrial target in the eyepiece.

![Align (Day) · select a corner or the center](assets/lcd/en/align_day_quadrants.png)
![Align (Day) · 8x zoom and fine adjustment with the keypad](assets/lcd/en/align_day_fine.png)

1. Press `□` to begin. The handset enters number mode automatically.
2. Press **`5` for the center**, `7` for upper left, `9` for upper right, `1` for lower left, or `3` for lower right. Each selection enlarges that part of the current view, progressing through 2x, 4x and 8x.
3. Fine adjustment starts at 8x. To start earlier, move the R joystick once. The first movement leaves the marker in place.
4. **Use L to move the mount while adjusting the marker with the keypad.** Each press moves the marker one screen pixel. Use `8 / 2 / 4 / 6` for up / down / left / right and `7 / 9 / 1 / 3` for diagonals. R also moves the marker along either axis. The `5` key is inactive during fine adjustment.
5. Place the marker over the target centered in the eyepiece. Press `□` to save or `0` in number mode to cancel and keep the previous alignment.

Adjust exposure with `+ / −` in function mode. Press `M` to return to number mode. In the quick menu, Center restores the full view and centers the marker. Exp Auto restores automatic exposure.

### 4.4 GPS Status

**Path:** `Start → GPS Status` or `Tools → Place & Time → GPS Status`

![GPS Status · receiver information](assets/lcd/en/gps_status.png)

Check the location-fix status and satellite information. If a fix is unavailable, wait with an open view of the sky. Where GPS is unavailable, enter location and time manually as described in chapter 11. Leave with `←`.

### 4.5 INDI

**Path:** `Start → INDI` · **Visibility:** `Settings → Mount & GoTo → Mount Control → On`

The menu contains STATUS, INIT, and Guide. Changing Mount Control restarts MFNavis. Connection, automatic movement, mount alignment, and Guide controls are described in chapter 9.

## 5 Inspecting the center object in Chart

**Path:** `Chart` · **Before you start:** A pointing direction must be available to draw the chart.

![Chart · stars and chart at the current pointing direction](assets/lcd/en/chart.png)

| Control | Action |
|---|---|
| + | Zoom in |
| − | Zoom out |
| Tap □ | Restore the camera field of view at 1× |
| Tap → | With Center Object on and an object identified at the center, open its details in camera view |
| ← / Hold ← | Previous screen / main menu |
| Hold → | Open the most recent object if available |
| ↑ / ↓ / R center | No default action |
| Hold □, then ↓ | Open settings from the chart quick menu |

As you move the telescope, the chart updates to the current direction. Change orientation, reticle, constellation lines, deep-sky objects, and coordinate display in `Settings → Chart & View`.

Chart starts at the field of view of the square camera crop. It uses the plate scale from a successful solve, then the camera and lens profile, with 10.2° as a fallback. Use `+` and `−` to step between the camera field and 5°, 10.2°, 20°, 30° and 60°. Steps within 0.3° of the camera field merge. The first solve preserves a manual zoom.

**Reading the reticle**

| Visible field | Segmented ring diameters |
|---|---|
| 32° and wider | 16°, 8°, 4° |
| 16° to under 32° | 8°, 4°, 2° |
| Under 16° | 4°, 2°, 0.5° where they fit |

The solid circle estimates the field of the selected telescope and eyepiece using the field stop, or apparent field divided by magnification when the field stop is unknown. It takes priority over overlapping guides. Zoom in if the circle is smaller than two pixels and disappears. These guides appear in Chart, the Align preview, the object camera view and LiveCam Mark. They leave alignment and GoTo coordinates unchanged.

**Overlay the sky chart on the camera image**

1. Check the center object name in Chart and tap `→` to open its camera view.
2. Tap `→` again. Stars, constellation lines and object markers appear over the image. A diamond marks the selected object. Use `+ / −` to zoom the image and map together at 1×, 2× or 4×.
3. Tap `←` for the camera alone, then `←` again for Chart. With the map on, `→` opens LOG if pointing is available.

`IMU MAP` is an estimated chart and may be offset from the camera image. A successful solve switches to `MAP`. `MAP?` means neither source is available. The map returns automatically when pointing updates. `□` clears the overlay and advances to the next detail view.

**GoTo in Chart** uses `G` or number `5`. With Center Object on and an object selected, the mount targets that object. With the setting off or no object selected, it targets the field center. An aligned IMU or initial magnetic heading allows GoTo before a solve. Stop with `X` or number `0`.

## 6 Finding targets with Objects

![Objects menu and navigation to object details](assets/objects_menu.png)

### 6.1 Choosing an object list

| Menu | How to use it |
|---|---|
| All Filtered | Open all objects matching the current filters. Select with ↑ / ↓ and open details with →. |
| By Catalog | Select a catalog and press →. Includes Planets, Comets, NGC, Messier, DSO..., and Stars.... |
| Recent | Reopen objects viewed during the current run. Empty if no objects have been viewed. |
| Obs Lists | Select a previously supplied observing-list file and open it with →, then select an object. |
| Custom | Enter RA and Dec for a target outside the catalogs. Move between fields with ↑ / ↓, enter numbers, and confirm with →. |
| Name Search | Enter a name and press → to open results, then select an object. |
| Set Filters | Choose catalogs, object types, altitude, magnitude, and observation status. |

![Objects · lists and search menus](assets/lcd/en/objects_menu.png)

**Catalog groups**

| Group | Included catalogs |
|---|---|
| Direct entries | Planets, Comets, NGC, Messier |
| DSO... | Abell Pn, Arp Galaxies, Barnard, Caldwell, Collinder, E.G. Globs, Harris Globs, Herschel 400, IC, Lynga Opn Cl, Messier, NGC, Sharpless, TAAS 200 |
| Stars... | Bright Named, SAC Doubles, SAC Asterisms, SAC Red Stars, RASC Doubles, WDS Doubles, TLK 90 Variables |

### 6.2 Finding objects by number and changing the list view

In a catalog list, number keys jump to an object near that number. For example, press `3`, then `1` in Messier, **check that the selected name is M31**, and press `→`. If filters hide the target, that number may select a different object.

![Messier · entering M31](assets/lcd/en/messier.png)

Press `□` to change the list view. While a numeric-entry indicator is visible, `□` clears it. Select `hold □ → left Sort` to choose Nearest or Standard sorting; right Filter opens filters directly. The Comets quick menu also offers Refresh.

### 6.3 Name Search: search by name

**Path:** `Objects → Name Search`

![Name Search · character-key layout](assets/lcd/en/name_search.png)

1. Enter a name with the number keys using the displayed letter layout. In Multi-Tap, press the same key repeatedly to select a letter. In T9, press the corresponding key once for each letter.
2. Press `−` to delete the last character and `+` to insert a space. Press `□` to change the character layout.
3. Press `→` to open results. Select a result with `↑ / ↓` and open details with `→`.
4. Return from results to the search-entry screen to edit the name and search again.

Choose the input method in `Settings → Controls → Search Input`. You can also enter text with an external keyboard.

### 6.4 Set Filters: filter lists

**Path:** `Objects → Set Filters`

![Set Filters · filter entries](assets/lcd/en/filters.png)
![Type · multiple selections](assets/lcd/en/filter_multi.png)

| Entry | Control and effect |
|---|---|
| Reset All | Select Confirm and press → to restore default filters; Cancel returns. |
| Catalogs | Use → to select / clear multiple catalogs included in All Filtered. |
| Type | Use → to select / clear object types such as galaxies, clusters, nebulae, stars, planets, and comets. |
| Altitude | Choose a minimum altitude: None or 0°, 10°, 20°, 30°, 40°. |
| Magnitude | Choose the maximum magnitude shown: None or 6–15. Larger numbers include fainter objects. |
| Observed | Choose Any, Observed, or Not Observed to filter by observation records. |

**Name Search and Recent are unaffected by the ordinary list filters.** Check filters first if an object is missing from a catalog or observing list. Altitude filtering requires the correct location and time.

### 6.5 Object details and movement guidance

**Path:** `Objects → an object list → select an object → →`

![M45 · movement guidance and tracking border](assets/lcd/en/object_push.png)
![M45 · camera view and tracking border](assets/lcd/en/object_camera.png)
![M45 · description view](assets/lcd/en/object_description.png)

Details open in **camera view**. Press `□` to cycle through **object image → description → contrast information → movement guidance → camera**. Follow the arrows and remaining angle in guidance view.

| Control | Action |
|---|---|
| ↑ / ↓ | Previous / next object in the current list |
| + / − | Zoom in / out in camera view; next / previous portion of a description; change eyepiece in other views |
| → | In camera view from Chart, show the map. Otherwise open LOG if pointing is available |
| ← | Remove the map or return to the list or Chart |
| Function G / number 5 | Request GoTo to the selected object |
| Function X / number 0 | Stop motion, tracking and automatic corrections |
| Function A | Temporarily align on the selected object |
| Function C | Cycle GoTo type for this session |
| L joystick or numbers 8 / 2 / 4 / 6 | Hold to move north / south / west / east |
| Function `<` / `>` | Decrease / increase manual speed |

Mount controls require Mount Control to be enabled and a connected mount. When GoTo Type is Off, neither `G` nor number `5` will initiate movement. After a request message, also check actual movement and arrival status.

**Tracking border in the Push view:** After GoTo completes, a rectangular border appears below the title bar around the guidance and camera views when the mount is tracking the currently selected object.

- **Appearance:** A dark outer line and bright inner line remain visible against bright camera images and dark backgrounds. The bright line follows the display color setting and remains visible in night mode.
- **When it disappears:** Tracking stops, a new GoTo or manual movement begins, the mount parks, an error or disconnect occurs, or fresh status information is unavailable. Viewing a different object from the tracked target also hides the border.
- **Checking arrival:** The border is absent during ordinary GoTo motion and pulse-guide arrival corrections. Once movement completes, check the border, remaining angle, and status at the bottom together.

To align the eyepiece center using the selected object, center it in the eyepiece and select `hold □ → down ALIGN → right ALIGN`. Left CANCEL in the submenu returns. This ALIGN aligns camera and eyepiece centers; mount Sync is a separate command.

### 6.6 LOG: record an observation

Open LOG with `→` in object details. In camera view from Chart, press `→` once for the map and again for LOG. Select a field with `↑ / ↓`. For ratings, enter `0–5` or cycle values with `→`. Press `→` on observing conditions or eyepiece to open a selection screen. Select the save entry and press `→`; Logged! appears and the details screen returns.

![LOG · observation ratings](assets/lcd/en/log.png)

Conditions includes Transparency and Seeing. Choose NA, Excellent, Very Good, Good, Fair, or Poor to describe the conditions, then apply with `→`.

### 6.7 Custom: enter coordinates

**Path:** `Objects → Custom`

![Custom · RA / Dec fields](assets/lcd/en/custom_coordinates.png)

Move between fields with `↑ / ↓` and enter RA and Dec with the number keys. Press `−` to delete a digit. In the Dec degrees field, `+` changes the sign; in Epoch, `+` changes the coordinate reference epoch. Press `□` to change the coordinate-entry format. Check every value and confirm with `→`, or leave without saving with `←`.

## 7 Checking sky brightness with SQM

**Path:** `SQM` · **Meaning:** Shows the brightness of the sky toward which the camera points, in mag/arcsec². A larger number means a darker sky.

![SQM · sky-brightness value and units](assets/lcd/en/sqm.png)

| Control | Action |
|---|---|
| □ | Switch between measurement and sky-condition description |
| + / − | Next / previous portion of the description |
| ← | Return to the previous menu |
| Hold □ → left CALIB | Open the SQM calibration wizard |
| Hold □ → down SWEEP | Open exposure-based SQM diagnostic measurements |

Moonlight, clouds, twilight, and the camera's pointing altitude affect readings. Compare changes at one location using similar directions and conditions. Basic brightness measurement may continue even if plate solving fails. Entering SQM switches exposure behavior for measurement; leaving restores normal exposure behavior.

### 7.1 SQM Calibration

**Path:** `SQM → hold □ → left CALIB → SQM Calibration`

![SQM Calibration · introduction](assets/lcd/en/sqm_calibration.png)

1. Open CALIB and press `□` to start.
2. At the lens-cap instruction, put the cap on and press `□`. Wait for frame collection to finish.
3. At the cap-removal instruction, remove the cap and press `□` to collect sky frames.
4. Review the analysis and results, then leave with `□`.

`0` cancels at the introduction and cap-on instruction. At the cap-off instruction or during sky-frame collection, it **skips sky frames and proceeds to analysis**. Do not use `0` as a cancel button during cap-on frame collection.

### 7.2 SQM Sweep: diagnostic measurements

**Path:** `SQM → hold □ → down SWEEP → SQM Sweep`

![SQM Sweep · enter 2130 for a 21.30 reference](assets/lcd/en/sqm_sweep.png)

If you know a reference SQM value, enter four digits: for example, `2130` means **21.30**. Press `−` to delete the last digit and `□` to confirm. With an empty entry, `0` or `□` continues without a reference value.

At confirmation, press `□` to start collection; press `□` again after completion to leave. Here, `0` cancels at confirmation. SWEEP helps diagnose how readings change with exposure.

## 8 Changing display and observing settings

![Settings menu structure](assets/settings_menu.png)

![Settings · settings menu](assets/lcd/en/settings_menu.png)

### Get started with Quick

![Check the current language](assets/lcd/en/quick.png)
![Review changes and check for a restart](assets/lcd/en/quick_review.png)

Open `Settings → Quick`. New units show the board defaults. Configured units show saved values.

1. Change a value with **R ↑ / ↓**. Press **R →** to accept or skip each step. Go back with **R ←**.
2. On A0 the order is Language → Mount Type → Mount Control → GoTo Type and Track Guide → Exposure → Center Object → OLED Bright → Key Light → Dim After → Off After Dim. Disabling mount control skips GoTo and tracking. Disabling dimming skips the OLED off delay. Other boards include Body Type after Language and omit the OLED off delay.
3. Review changes with **R ↑ / ↓** and press **□** to save together. Changes to Language, Body Type, Mount Type or Mount Control restart the app once. Finish motion and tracking first. With no changes, **□** exits without saving.
4. To discard edits press **R ←** at the first step or hold **R ←** to return to the main menu. Skipped options keep their saved values.

Use Camera for lens measurement and gain trials, Connections for networking and section 9.1 for the mount connection and port.

### 8.1 Display

![Display](assets/lcd/en/settings_display.png)

**Path:** `Settings → Display → entry → choose a value → →`

Select **Theme** with R ↑ / ↓ and press R → to apply immediately. Night is the default. Red keeps the same red menus, text, reticles and charts as Night and shows the camera image in colour.

![Night · red menus and camera](assets/lcd/en/theme_night.png)
![Red · red menus and colour camera](assets/lcd/en/theme_red.png)
![White · white menus and colour camera](assets/lcd/en/theme_white.png)
![Gray · gray menus and colour camera](assets/lcd/en/theme_gray.png)

With the IMX678 colour camera, Red, White and Gray use a fixed white balance calibrated on white paper. It stays active when Soft IR Cut is off. Whites may look different under other lighting.

**Soft IR Cut** reduces red and magenta casts in the colour preview under Red, White or Gray. It can also mute genuinely red objects. Software cannot isolate infrared light from RGB data as an optical IR filter can. Monochrome cameras display grayscale images.

![Soft IR Cut · Off by default](assets/lcd/en/soft_ir_cut.png)

Correction runs on the LCD-sized camera layer before text, reticles and chart overlays. RAW data, saved photographs, exposure control, plate solving, focus measurements and Web LiveCam video remain unchanged. Night remembers the setting and bypasses it.

![Language · selected-value indicator](assets/lcd/en/setting_select.png)

| Entry | Values | Purpose |
|---|---|---|
| Theme | Night (default), Red, White, Gray | Night shows a red camera image. Red, White and Gray show colour video |
| Soft IR Cut | Off (default), On | Reduce red and magenta casts on the LCD camera layer |
| Key Light | −4–3 | Keypad lighting. For OLED brightness, hold □ and press + / − in function mode |
| OLED Bright | Presets from 8 to 255 | Also includes the current level set using □ and + / − |
| Dim After | Off, 10s, 20s, 30s, 1m, 2m | Idle time before sleep |
| Off After Dim (A0) | Off, 30s, 1m, 5m (default), 10m, 30m | Time from dimming until the OLED turns off |
| Menu Anim | Off, Fast, Medium, Slow | Menu transition speed |
| Scroll Speed | Off, Fast, Medium, Slow | Scrolling speed for long text |
| Controls → Search Input | Multi-Tap, T9 | Text-entry method for name search |
| Chart & View → Az Arrows | Default, Reverse | Azimuth arrow direction in movement guidance |
| Language | English, German, French, Spanish, Korean, Chinese | LCD UI language; select English for English |

**Two-stage sleep on MFNavis_A0** helps reduce OLED burn-in. By default, the display and keypad LEDs dim after one minute of inactivity. Five minutes later, the OLED turns off. The keypad LEDs stay dimly lit to show the unit is still running. For example, if your last input was at 21:00, the panel dims at 21:01 and turns off at 21:06.

Set the delay after dimming in Settings → Display → **Off After Dim**. Select Off to keep the display dim. Setting Dim After to Off disables both stages. For ordinary keys, press once to wake the display and again to operate it.

The display stays bright during a GoTo slew. Tracking and remote communication continue when the OLED turns off. Both sleep stages use the LED rules in section 3.1 at reduced brightness. On the first press, `M` changes modes and `X` stops motion, as does number `0` on screens where it means Stop All.

Fine tracking, remote connections, regular polling and LiveCam keep observations active even with the display off. After Stop, an open remote connection keeps observations active. When fully idle, capture, plate solving and coordinate integration pause at the first stage.

### 8.2 Chart & View: chart display

**Path:** `Settings → Chart & View → entry → choose a value → →`

| Entry | Values and effect |
|---|---|
| Coordinates | Horizontal: horizon orientation; EQ (Auto): automatic equatorial orientation; EQ (North-up) / EQ (South-up): north / south celestial pole upward |
| Reticle | Off / Low / Medium / High: central reticle brightness |
| Eyepiece FOV | On (default) / Off. Toggle the solid eyepiece circle independently. |
| Constellation | Off / Low / Medium / High: constellation-line brightness |
| DSO Display | Off / Low / Medium / High: deep-sky-object display brightness |
| RA/DEC Disp. | Off / HH:MM / Degrees: coordinate display format |
| Center Object | On shows the name, enables → for details and prioritizes the named object for GoTo. Off targets the field center. |

Before location is available, chart orientations that require it may use a temporary orientation. Check the upward direction again after acquiring a GPS location.

### 8.3 Object Image: object images

In `Settings → Chart & View → Object Image`, enable **NSEW Labels** with On for direction labels, and **Object Size** with On for object-size and orientation outlines. Choose Off to disable them. Open each entry and select the desired value with `→`.

### 8.4 Exposure and Gain

| Path | Values | Control |
|---|---|---|
| Settings → Camera → Exposure | Auto, 0.025s, 0.05s, 0.1s, 0.2s, 0.4s, 0.8s, 1s | Select with ↑ / ↓, apply with →. Auto adjusts exposure using star detections and image brightness. Numeric values set fixed durations. |
| Settings → Camera → Gain | Profile, 1x, 2x, 4x, 8x, 12x, 15x, 16x, 20x, 22x, 24x, 30x | Select with ↑ / ↓, apply with →. Profile uses the camera profile's reference value |

Longer exposures can capture more stars but may elongate them during movement. Actual supported exposure and gain ranges depend on the sensor. Temporary exposure in Focus is separate from the observing exposure setting in Settings.

### 8.5 WiFi Mode and Mount Type

Settings → Connections → WiFi Mode · Settings → Mount & GoTo → Mount Type

| Entry | How to use it | Check afterward |
|---|---|---|
| WiFi Mode → Client Mode | Connect to an existing wireless network | Check the address in Tools → Status |
| WiFi Mode → AP Mode | Let MFNavis provide a wireless access point | Connect to MFNavisAP, then open http://10.10.10.1 |
| WiFi Mode → AP+STA Mode | Use an access point and an existing network together | Check both connections in Status |
| Mount Type → Alt/Az | Select an altitude-azimuth telescope mount | Check the value after MFNavis restarts |
| Mount Type → Equatorial | Select an equatorial telescope mount | Check the value after MFNavis restarts |

Changing WiFi mode may disconnect your phone or computer. Reconnect to the network and address appropriate for the new mode.

## 9 Connecting and moving an INDI mount

**INDI MOUNT detailed settings:** Open the MFNavis web server on a phone or PC and select **INDI**. You can configure USB or network connections, mount limits, multi-point alignment, backlash, GoTo / Guide, and SkySafari. See 14.1 for web access, 14.4 for connections, and 14.5–14.7 for the other settings.

### 9.1 Enabling mount control

![Mount & GoTo](assets/lcd/en/settings_mount.png)

1. Select `Settings → Mount & GoTo → Mount Control → On`. MFNavis restarts.
2. Request connection with `Start → INDI → INIT → Connect`.
3. In `Start → INDI → STATUS`, check connection, coordinates, tracking, and Home / Park status.
4. Once location and time are ready, select `INIT → Set Location` to send them to the mount.
5. To use a parked mount, select `INIT → Unpark` and check status.

![STATUS · connection status](assets/lcd/en/indi_status.png)

When Mount Control is Off, `Start → INDI` is hidden. Only Mount Control and Mount Type remain in `Settings → Mount & GoTo`. For a first connection or a changed transport, configure the web **INDI → LX200 OnStepX Driver Connection** section first (14.4). Its heading also includes the current driver's name. Check STATUS for successful connection even after an LCD request message appears.

### 9.2 INIT commands

**Path:** `Start → INDI → INIT → select a command → →`

![INIT · command selection](assets/lcd/en/indi_init.png)

| Entry | Purpose | Check afterward |
|---|---|---|
| Connect | Request INDI mount connection and initialization | Connection and coordinates in STATUS |
| Set Location | Send current location and time to the mount | Synchronization status and error notices |
| Reset Pointing | Request rebuilding of the current pointing-coordinate reference | Updated pointing display |
| Park | Request movement to the configured park position | Park status in STATUS |
| Unpark | Request unparking | Unpark status in STATUS |
| Set Home | Request setting the current position as Home | Home status and device response |
| Return Home | Request movement to Home | Completed movement and Home status |
| Set-Park | Request setting the current position as the park position | Device response and park settings |
| Restart INDI | Request an INDI driver restart | Reconnection and received coordinates |

Support varies by mount and driver. Park and Return Home can move the telescope; check the movement path before executing them.

### 9.3 Guide: manual movement and Sync

**Path:** `Start → INDI → Guide`

![Guide · function mode](assets/lcd/en/indi_guide.png)
![Guide · number mode](assets/lcd/en/indi_guide_numeric.png)

**Press `X` in function mode to stop all motion.** This turns off tracking and guide correction and clears the GoTo and refinement targets. Pressing `X` again leaves correction off. To toggle correction alone, press `0` in number mode. Enabling correction requires a valid GoTo target.

The LCD shows the manual speed at the top and the current correction state and key hints at the bottom. Press `M` to switch modes and update the hints.

| Control | Action in Guide |
|---|---|
| Hold L joystick or numbers 8 / 2 / 4 / 6 | Move north / south / west / east. Release to stop manual motion |
| Function `<` / `>` | Decrease / increase manual speed |
| Function `X` | Stop motion, tracking and guide correction |
| Number `0` | Toggle guide correction |
| `□` | Sync the mount to the current sky direction |
| R ← | Stop manual movement and return to the previous menu |

An external letter keyboard can use `q / w / e`, `a / s / d`, and `z / x / c` as a direction pad. `s` stops manual movement; `, / .` decrease / increase speed. Custom key mappings can change these actions.

If a current direction is unavailable for Sync, No solve appears. **In Guide, □ sends Sync rather than switching views.**

### 9.4 Multi Align: multi-point alignment

**Path:** `Settings → Mount & GoTo → Multi Align`

![Multi Align · point count](assets/lcd/en/multi_points.png)
![Multi Align · Manual / Auto](assets/lcd/en/multi_mode.png)

1. Adjust the number of alignment points with number keys or `+ / −`. Press `→` or `□` to continue.
2. Select Manual / Auto with `↑ / ↓`, then begin with `→` or `□`. At this step, `1` also starts Manual, and `2` starts Auto.
3. In Manual, choose a star with `↑ / ↓` and move to it with `→` or `□`. In Auto, follow the instructions during preparation and movement.
4. On the adjustment screen, use mount direction controls to center the star. Adjust speed with `<` / `>` in function mode and **confirm the current point with □**.
5. Complete the required points and check completion status.

During adjustment, `←` returns to star selection in manual mode; in automatic mode, it cancels the current process and returns to mode selection. At the adjustment step, `0` cancels alignment and exits. Star lists and automatic startup depend on location, time, plate solving, available stars, and mount status.

### 9.5 Backlash

**Path:** `Settings → Mount & GoTo → Backlash`

![Backlash · RA / DE entry](assets/lcd/en/backlash.png)

Select the RA axis with `+` or DE axis with `−`. Enter values with number keys and press `□` to send both axes. `→` requests automatic backlash measurement for the selected axis. The input range is 0–999; `0` clears the selected axis's input. **Here, 0 is not entered as a digit.** Check the device's values, units, and support for automatic measurement.

### 9.6 GoTo and tracking corrections

GoTo Type and Track Guide appear directly under Mount & GoTo when Mount Control is on. Open Guide Setup for the entries from GoTo Recovery onward.

**Path:** `Settings → Mount & GoTo → entry → choose a value → →`

| Entry | Values | Meaning |
|---|---|---|
| GoTo Type | Off / INDI Mount / MFNavis | Disable automatic movement / use mount GoTo / use MFNavis coordinate-based movement and corrections |
| Track Guide | Off / On | Correct the target position during tracking |
| GoTo Recovery | Off / On | Use GoTo to return after a large target deviation |
| Retry Angle | 0.25°, 0.5°, 1°, 2°, 3° | Deviation angle used to decide GoTo recovery |
| Retarget | Off / On | Update the tracking target to a new direction after manual movement |
| Max GoTos | 3, 5, 10, 15, 20 | Maximum repeated moves during MFNavis GoTo |
| Flip RA/Az | Off / On | Reverse RA / azimuth correction direction |
| Flip Dec/Alt | Off / On | Reverse Dec / altitude correction direction |

After reversing a correction direction, check with small movements that target error decreases. Retarget changes the tracking target; it does not automatically change the catalog object selected in object details.

## 10 Configuring hardware in Settings

### 10.1 Hardware and input devices

Open Camera, Sensors, Connections or Controls in Settings.

![Sensors](assets/lcd/en/sensors.png)

| Entry | Control and checks |
|---|---|
| Sensors → Body Type | Choose the actual assembly orientation: Left, Right, Straight, Flat v3, Flat v2, or AS Bloom, then press →. Check orientation after restart |
| Camera → Camera Type | Choose the installed sensor and press →: IMX678 (Auto), v2 - imx477, v3 - imx296 Mono, v3 - imx296 Color, v3 - imx462 Mono, v3 - imx462 Color. Sensor changes can require reboot; some variant changes restart the software. Follow the screen instructions |
| Camera → Lens | Use the lens selection and measurement procedure below |
| Camera → Distortion | Use the distortion calibration procedure below |
| Sensors → GPS Settings | Match GPS Type, GPS Baud Rate, and GPS Port to the receiver |
| Sensors → Time Sync | Configure time synchronization and its sources |
| Connections → Bluetooth | Scan, pair, and reconnect external input devices |
| Controls → Gamepad | Test buttons and assign them to functions |
| Controls → Key Mapping | Test keys and assign them to functions |
| Connections → WiFi Recover | Request recovery with Confirm →; return with Cancel |

Camera Mono / Color refers to the sensor's monochrome or color variant, rather than a display color option.

### 10.2 Lens: selection and measurement

**Path:** `Settings → Camera → Lens`

| Choice | How to use it |
|---|---|
| 4mm, 6mm, 8mm, 10mm, 12mm, 16mm, 25mm | Choose the camera lens's focal length and press → |
| Manual (mm) | Enter a focal length and confirm with ←. Delete the last character with −; switch the character layout with □ to enter digits and a decimal point |
| Auto (Measure) | Start measurement with →. Point toward stars in a sky field that can be plate-solved and check progress |

Automatic measurement collects usable frames and evaluates the result. Check the measured focal length afterward. During measurement, `←`, `□`, or `0` cancels and exits. **Lens values describe the MFNavis camera lens**; manage the telescope focal length in Equipment.

### 10.3 Distortion: calibration

**Path:** `Settings → Camera → Distortion`

1. Select Status to check calibration for the current camera and lens.
2. Point at a star field, select Measure Sky, and press `→` to measure.
3. Check collection progress and results. After completion, check Status to confirm application.
4. During measurement, `←`, `□`, or `0` cancels and exits. Cancel Measurement in the menu also requests cancellation.

Reset clears the calibration when Confirm is selected; Cancel returns. Check the calibration for your current combination after changing the camera or lens.

### 10.4 GPS Settings and Time Sync

| Path | Values and control |
|---|---|
| GPS Settings → GPS Type | Choose UBlox / GPSD (generic), then →. MFNavis restarts |
| GPS Settings → GPS Baud Rate | Choose 9600 (standard) / 115200 (UBlox-10) to match your receiver, then → |
| GPS Settings → GPS Port | Choose Auto or the connected port, then →. Ports: ttyAMA1, ttyAMA2, ttyAMA3, serial0, ttyAMA0, ttyAMA10, ttyS0, ttyACM0, ttyUSB0 |
| Time Sync → Time Sync | Select Off / On for time synchronization |
| Time Sync → Chrony Source | Select Off / On for the Chrony time source |
| Time Sync → GPS Source | Select Off / On for the GPS time source |
| Time Sync → RTC Sync | Select Off / On for RTC synchronization |

After applying changes, check reception and synchronization in `Tools → Place & Time → GPS Status / Time Sync`. An incorrect port or baud rate prevents GPS reception.

### 10.5 Bluetooth: connect input devices

1. Open `Settings → Connections → Bluetooth` and put the external keyboard into pairing mode.
2. Select Scan and press `→`. Choose the device and press `→` to open its action menu.
3. Select Pair+Connect, press `→`, and follow the pairing instructions.
4. Check connection status and test actual key presses.

Reconnect reconnects a known device; Refresh updates the list. In a device's action menu, Connect / Disconnect connect / disconnect, Pair Again repeats pairing, and Remove removes registration. Press `←` to close the action menu or pairing.

### 10.6 Gamepad and Key Mapping

Settings → Controls

| Screen | How to use it |
|---|---|
| Gamepad | Open Test Buttons with → to test buttons. Select a function, press →, then press the desired button on the connected device to assign it. |
| Key Mapping | Test Keys shows onboard and external input. In F Keys, choose an onboard function key and assign an action. Off removes its assignment. |

Press `←` to leave testing or cancel assignment. You can also select an action first and press a key. `M`, `□` and the four R directions are reserved. Custom assignments take priority. **Clear All also removes default onboard function assignments.** To restore them, use F Keys to reassign F7(A), F8(`<`), F9(`>`), F5(G), F1(C) and F0(X) as listed in section 3.1.

### 10.7 IMU: movement sensor

**Path:** `Settings → Sensors → IMU`

| Entry | Control and effect |
|---|---|
| Sensitivity | Off / Very Low / Low / Medium / High: movement-detection sensitivity; changes restart MFNavis |
| Compass | Off (default) checks magnetic north at startup only. On keeps the compass active during use. Changes restart the app. |
| Calibration → Save | Request saving the current sensor calibration |
| Calibration → Load | Request loading saved sensor calibration |
| Calibration → Clear | Request deleting saved sensor calibration |

Select each command and press `→` to run it. These functions require the corresponding physical sensor.

MFNavis A0 checks magnetic north for up to five seconds at startup. Keep the telescope still during this check if possible. If no heading is available, the device continues with your saved setting. Solving and alignment remain available as usual.

## 11 Checking status and managing MFNavis with Tools

![Tools menu](assets/lcd/en/tools.png)

![Tools menu structure](assets/tools_menu.png)

### 11.1 Status

**Path:** `Tools → Status`

![Status · device-status summary](assets/lcd/en/status.png)

Use `→` on the R joystick to advance and `←` to go back. From Overview, `←` returns to Tools. Scroll long pages with `↑ / ↓`. A dash pair indicates missing or unavailable data.

| Page | Readings |
|---|---|
| Overview | Last solve, GPS, mount, camera, IP address, CPU temperature and screen state |
| Camera | Sensor, exposure, gain, capture FPS, processing time and acceptance rate over the latest 30 or fewer solve results |
| Mount | Connection, GoTo, tracking, guide correction, error in arcminutes and manual speed |
| Position | RA/Dec, azimuth/altitude, solution source, IMU, GPS, local time and UTC |
| Network | Wi-Fi mode, IP address, SSID and remote connection count |
| Power | Screen and camera state, activity keeping the device awake, dim and off timers and CPU temperature |

### 11.2 Equipment: telescope and eyepiece

**Path:** `Tools → Equipment`

![Equipment · telescope and eyepiece](assets/lcd/en/equipment.png)

Choose the telescope or eyepiece row with `↑ / ↓`, then open its selection list with `→`. Select the equipment and press `→`, then return to Equipment to check magnification and field of view. Lists depend on your saved equipment configuration. Register and edit equipment in the web equipment-management screen.

### 11.3 Place & Time: location and time

**Path:** `Tools → Place & Time`

![Place & Time](assets/lcd/en/tools_place.png)
![Enter Coords · latitude entry](assets/lcd/en/location_entry.png)
![Set Time/Date · time entry](assets/lcd/en/time_entry.png)

| Entry | How to use it |
|---|---|
| GPS Status | Check location-fix status and satellite information; return with ←. |
| Sync Status | Check time synchronization status. Configure it in Settings → Sensors → Time Sync. |
| Location → Load Location | Select a saved place with ↑ / ↓ and open its action menu with →. Select Load and press →. The loaded place also becomes the default. |
| Location → Enter Coords | Enter latitude → longitude → altitude. Enter digits and press → to advance fields and screens. Confirming the final altitude applies the location. |
| Location → Save Location | Enter a name for the current location and confirm with ←. |
| Set Time/Date | Acquire a location first, enter local time, then press → for the date. Both take effect after confirming the date. |
| Reset → Reset Location → Confirm | Clear the current location, then acquire it again through GPS or manual entry. |
| Reset → Reset Time/Date → Confirm | Clear current time/date status, then set it again from a time source or manual entry. |

In coordinate entry, use `+` to change sign and check N / S and E / W indicators. `−` deletes the last digit in the current field. In numeric entry, `←` moves to the previous field or cancels at the first field. **Time entry cannot proceed until a location is available.** Use local time at the observing location.

A saved place's action menu also offers Rename and Delete. Confirm the new name with `←`. Selecting Delete and pressing `→` deletes the place directly; `←` closes the action menu.

### 11.4 Polar Align

Open `Tools → Polar Align` to align an equatorial mount.

Press `□` to begin the instructions. Rotate the equatorial setup, stop at each position, and press `□` to request a plate-solving measurement. After the required measurements, adjust the mount's polar-alignment controls using the displayed altitude and azimuth corrections. `−` cancels the current collection while waiting for a measurement, or resets at other steps. At the AIM step with at least two collected points, `0` can also calculate corrections. On the correction screen, `□` starts a new measurement, so review the result first.

### 11.5 Diagnostics

![Diagnostics](assets/lcd/en/diagnostics.png)

- **Console** lets you scroll through messages using `↑ / ↓`. Number keys leave the clock and camera unchanged.
- **Test Mode → On → Confirm** switches to saved test images while keeping your location and time. When the title bar shows `TEST`, select Off → Confirm before observing. Restarting the app also ends the test.
- **Telemetry → Record** controls coordinate and sensor recording. Images controls whether to include frames. Replay lets you select a recording. This stops live capture and reproduces the recorded session. Select Stop replay in the same list to resume live operation.

### 11.6 System

![System](assets/lcd/en/system.png)

Information shows the version, commit, board, sensor and storage space.

**Software Upd:** With internet access, open `Tools → System → Software Upd`. If an update is offered, select update or Cancel with `↑ / ↓` and press `→`. Updating cannot start if no update is available or release information cannot be fetched. If an OS migration confirmation appears, review its conditions before continuing. Maintain power throughout installation.

| Entry | What happens after confirmation |
|---|---|
| Backup | Saves one local copy of preferences, replacing the previous manual backup. |
| Restore | Applies an LCD backup from the same board mode and restarts the app. |
| Factory Reset | Restores board defaults for user preferences and restarts the app. If there is no backup, it saves the current preferences first. |

LCD backups cover preferences such as display, controls, exposure, mount and sensor settings. Observations, equipment lists, saved locations, lens and alignment calibration stay in place. Use Web Tools to download a ZIP backup for storage elsewhere (section 14.12).

Stop GoTo, tracking, guiding or capture before starting Test Mode, replaying recordings, resetting location or time, installing updates, restoring settings or resetting preferences.

### 11.7 Power

![Power](assets/lcd/en/power.png)
![Shutdown · Cancel selected by default](assets/lcd/en/shutdown_confirm.png)

| Entry | Action |
|---|---|
| Sleep | Dims the display immediately on MFNavis boards. GoTo slews retain full brightness. Tracking, active capture and remote sessions continue while only the OLED turns off after the configured delay. |
| Restart App | Restarts the MFNavis application. |
| Reboot | Restarts the device including its operating system. |
| Shutdown | Requests a normal shutdown. Wait for completion before disconnecting power. |

Confirmation screens start on **Cancel**. Press `↓` on the R joystick to select Confirm, then `→` to proceed. During observations, restarting, rebooting and shutting down require a second confirmation. Cancel to continue observing.

## 12 Troubleshooting

### 12.1 Closing an error notice

LCD error notices remain until acknowledged. Read long notices with `↑ / ↓`, then close with `←`, `→`, or `□`. Closing returns to the previous screen; **it does not retry the failed command**. Investigate the cause, then request the action again if needed.

![ERROR · reading and closing the notice](assets/lcd/en/operation_error.png)

### 12.2 Checks by symptom

| Symptom | Checks and action |
|---|---|
| Cannot return from a menu | Check for active entry or alignment and use its cancellation procedure. During ordinary navigation, hold ← for the top-level menu. |
| No stars visible | Check lens cap and sky direction → exposure and focus in Focus. |
| No solve appears | Check star images in Focus → camera and lens settings → Status. |
| An object is missing | Search with Name Search → check altitude, magnitude, and type in Set Filters → use Reset All if needed. |
| → does nothing in Chart | Check Center Object is On, a solve or IMU direction is available and a center object is shown. |
| INDI menu is missing | Check Settings → Mount & GoTo → Mount Control is On. |
| GoTo does not start | Check Chart coordinates or selection in details → whether GoTo Type is Off → connection and Park in INDI STATUS → error notices. |
| Pointing is incorrect after movement | Check camera/eyepiece alignment, location/time, and Mount Type; check INDI mount alignment if needed. |
| No GPS fix | Check open sky → GPS Type, baud rate, and port → enter location/time manually if needed. |
| Time entry cannot proceed | Acquire an observing location first; confirm both local time and date. |
| Connection lost after WiFi change | Reconnect to the new mode's network → check the address in Status → use WiFi Recover if needed. |
| External keys behave unexpectedly | Check Key Mapping / Gamepad tests and mappings; also check the active screen's number-key meanings. |

When reporting a problem, include the error text, current menu path, intended action, software version, and mount/camera models. In number mode, hold `□` and press `0` to save a screen image.

## 13 Common menu paths

| Task | Menu path | Section |
|---|---|---|
| Focus the camera | Start → Focus | 4.1 |
| Align the eyepiece center | Start → Align / Align (Day) | 4.2–4.3 |
| Zoom the chart | Chart → function + / − | 5 |
| Camera view of the center object | Chart → identify center object → press R right | 5, 6.5 |
| Find M31 | Objects → By Catalog → Messier → 3, 1 → check name → → | 6.2 |
| Search by name | Objects → Name Search | 6.3 |
| Change object filters | Objects → Set Filters | 6.4 |
| Log an observation | Press → in details (twice in camera view from Chart) | 6.6 |
| Measure sky brightness | SQM | 7 |
| Adjust OLED brightness | In function mode, hold □ and press + / − | 3.1 |
| Review basic settings | Settings → Quick | 8 |
| Use the English LCD UI | Settings → Display → Language → English | 8.1 |
| Change exposure / gain | Settings → Camera → Exposure / Gain | 8.4 |
| Connect / check the mount | Start → INDI → INIT / STATUS | 9.1–9.2 |
| Move the mount manually | Start → INDI → Guide | 9.3 |
| Align the mount at multiple points | Settings → Mount & GoTo → Multi Align | 9.4 |
| Change automatic movement type | Settings → Mount & GoTo → GoTo Type | 9.6 |
| Measure lens focal length | Settings → Camera → Lens → Auto (Measure) | 10.2 |
| Configure external input | Settings → Connections → Bluetooth or Controls → Gamepad / Key Mapping | 10.5–10.6 |
| Choose telescope / eyepiece | Tools → Equipment | 11.2 |
| Enter location / time manually | Tools → Place & Time | 11.3 |
| Shut down normally | Tools → Power → Shutdown → Confirm | 11.7 |
| Web access / virtual keypad | Web Home / Remote | 14.1–14.2 |
| INDI MOUNT connection / detailed settings | Web INDI | 14.4–14.7 |

## 14 Using the web interface

Use the web pages in a browser on a phone, tablet, or PC. You can view the LCD, use a virtual keypad, search objects, and configure the INDI MOUNT, locations, equipment, and network. The images below are captures of the current web interface; IP addresses, equipment lists, and status values are examples.

### 14.1 Connecting and common controls

1. Connect your phone or PC to the same network as MFNavis. In the default AP configuration, join **MFNavisAP** and open **http://10.10.10.1**. Use your changed AP name or address if you have configured different values.
2. In Client mode, find the device IP in LCD `Tools → Status` and open `http://device-IP`. Add `:8080` if a development server is running on port 8080.
3. If a settings or control page opens Login, enter the configured device password. Web login uses the password of the system account running the MFNavis service.
4. Choose a page from the top navigation. On phones, open **☰** for the same menu. Select English or Korean in the language selector. Web and LCD languages are configured separately.
5. Use the save or apply button for the section you edited, then check its result message and current values. On the INDI page, **each settings section has its own apply button**.

The top bar also provides fullscreen and web-theme controls. The footer's **User manual** links open Korean or English editions, including before login. The manual's language selector keeps the current chapter.

| Web menu | Purpose | Instructions |
|---|---|---|
| Home | LCD screen, network, GPS, coordinates, and version | 14.2 |
| Remote | Virtual keypad beside the screen | 14.2 |
| Catalogs | Search, filters, object details, and sending targets | 14.3 |
| Observations | View and download observing sessions | 14.11 |
| Locations | Register, edit, and load observing locations | 14.8 |
| Equipment | Register and select telescopes and eyepieces | 14.9 |
| INDI | INDI MOUNT connection, controls, and detailed settings | 14.4–14.7 |
| Network Setup | AP, Client, AP+STA, and Wi-Fi settings | 14.10 |
| Tools | Offline cache download, password, backup, and restore | 14.12 |
| LiveCam | Camera preview, exposure, gain, and stacking | 14.13 |
| Logs | View and download operating logs | 14.12 |

### 14.2 Home and Remote

**Path:** Web navigation `Home` or `Remote`

![Home · LCD screen and device status](assets/web/en/home.png)

Home shows the device's current LCD image. The status table below it shows network address, GPS location, pointing coordinates, and software version. Edit icons beside network and GPS values open their settings pages.

![Remote · virtual keypad](assets/web/en/remote.png)

Remote sends arrows, digits, `■` and `+ / −` to the LCD. The onboard `M` mode switch does not change web buttons. Web digits follow the active screen, so `5` and `0` cannot always substitute for onboard `G` and `X`.

| Action | Virtual keypad sequence |
|---|---|
| Short press | Click or tap the desired key once |
| Long press | Select **Long**, then press the desired key. Example: Long → ← |
| Square-button combination | Select **■ +**, then press the desired key. Example: ■ + → + or − adjusts LCD brightness |
| Cancel a modifier | Click the selected Long or ■ + again |

Long and ■ + apply to the next key once, then clear. Select it again for another modified key. Number keys such as `5` and `0` may execute mount commands depending on the active LCD screen; check that screen first.

### 14.3 Catalogs: search and send targets

**Path:** Web `Catalogs`

![Catalogs · global search and catalog selection](assets/web/en/catalogs.png)

1. Enter `M31`, `NGC 224`, or a name in the global search and select a result. You can also open a catalog card.
2. Filter a catalog by name, type, constellation, magnitude, and observation status. **Up now** requires location information and a supported catalog. **Nearby** sorts by distance from the current pointing. Choose sorting by number, magnitude, or altitude where available.
3. Open an object to view its coordinates, magnitude, description, and altitude information. **Push to MFNavis** sends it to the device's object screen.
4. With Mount Control enabled and GoTo Type set to a value other than Off, sending a target can **also request automatic movement**. Check movement status and error. Use **Stop GoTo** to stop it. During multi-point alignment, movement follows the alignment workflow.

Returning to Catalogs may resume your previous catalog or object. Open the page's Catalogs breadcrumb or `/catalogs?home=1` for the catalog home. Use web observation marking and the LCD's detailed LOG entry according to the record you want to keep.

### 14.4 INDI MOUNT connection settings

**Path:** Web `INDI → Current INDI Driver State / LX200 OnStepX Driver Connection`

![INDI · LX200 OnStepX Driver Connection](assets/web/en/indi_connection.png)

1. Enable LCD `Settings → Mount & GoTo → Mount Control → On` and wait for MFNavis to restart.
2. Open **INDI Web Manager** on the web INDI page to select and start the profile and driver. This link opens port 8624 on the same device. Check the driver name and running state on the original INDI page.
3. Enter **INDI Server Host** and **INDI Server Port**. The local defaults are `localhost` and `7624`. These identify the INDI server, separately from the mount's own address and port.
4. Choose **Connection Type** and enter the transport settings below.
5. Click **Apply to INDI**. Check the result and driver state. If needed, request LCD `INIT → Connect` and check `STATUS`.

| Connection | Fields | Check |
|---|---|---|
| Network TCP | Choose OnStep Network Device, or use Manual IP or Host. Enter OnStep TCP Port | Device choices come from AP clients. Change the default TCP port 9999 if your mount uses another port |
| USB Serial | Choose USB Serial Port and Communication Speed, or enter a port manually | Connect the cable and reload the page to refresh the port list |
| USB automatic discovery | Select Auto (Find connected OnStep) and, if needed, Auto (Detect with port), then apply | Requires a local INDI server, running OnStepX profile, and enabled Mount Control. Check discovery messages and the final connection result |

OnStepX-specific connection, location-transfer, and mount-limit controls use the **LX200 OnStepX** driver. Other drivers may disable or omit support for these actions. **Restart INDI** restarts the driver; **REBOOT INDI** requests a reboot of the connected OnStep controller.

### 14.5 INDI location, time, and manual movement

**Path:** Web `INDI → Location and Time / Mount Control`

1. Use **Reload Current Values** to read MFNavis location and UTC time. Check latitude, longitude, and elevation, and edit the location if needed.
2. Click **Send Location and Time** and check progress and the result. The command uses MFNavis's current UTC time; the displayed time field is read-only. To change MFNavis location or time first, use GPS Settings or the LCD location/time menu (14.8, 11.3).
3. Check Home and Park states under **Mount Control**. Select **Manual Slew Rate**, then **hold a direction button** to move. Releasing it stops manual movement.
4. Choose **Pulse Guide Rate** and click **Save** for fine corrections. This value is separate from manual slew rate.

At Home sets the current Home position; Return Home moves there. Park moves to the park position, Unpark releases parking, and Set-Park sets the current park position. Check the telescope's surroundings before requesting movement. **Reset Pointing** under Pointing Coordinate Service rebuilds the coordinate reference.

### 14.6 INDI mount limits, alignment, and backlash

**Path:** Web `INDI → Settings`

| Section | Action | Verify |
|---|---|---|
| Mount Limits | Enter overhead, horizon, and east/west meridian limits; click Apply Mount Limits | Read back current values. Overhead: 60–90°; horizon: −30–30°; meridian: −180–180 minutes. Four meridian minutes equal 1°; meridian limits apply to German equatorial mounts |
| Multi-Point Align | Choose Align Mode, Align Points from 1–9, and Alignment Star for manual mode; click Start Align | Current alignment point and status messages |
| Backlash | Check axis names, enter corrections from 0–3600, and click Save Backlash | Current backlash and save result |

For manual multi-point alignment, select a star, click **GoTo Selected Star**, center it, and click **Confirm Point**. Repeat for the next point. In automatic mode, follow status messages. Use **Cancel Align** to cancel.

Backlash **Start Motion Test** performs actual round-trip GoTo movement. Check the repeat count, instructions, and results. Use **Continue Motion Test** when the test is waiting. Distinguish recommended candidates from stored values and confirm your chosen values with Save Backlash. Axis labels follow the mount type, such as RA/DEC or AZ/ALT.

Mount-limit inputs and their apply button are disabled when driver values cannot be read. In Alt/Az mode, meridian values may be reported by INDI without direct readback from the controller.

### 14.7 INDI GoTo / Guide and SkySafari settings

**Path:** Web `INDI → GoTo / Guide Settings`

![GoTo / Guide Settings · detailed web settings](assets/web/en/indi_goto.png)

| Setting | Purpose |
|---|---|
| GoTo Type | Off, INDI Mount, or MFNavis; shares the saved LCD setting in 9.6 |
| GoTo / Tracking Accuracy arcmin | Shared arrival and tracking tolerance in positive arcminutes |
| Tracking Guide | Enable corrections using solved coordinates |
| Tracking Guide GoTo Recovery (re-slew when off target by more than 3 deg) | Recover large errors by requesting another GoTo |
| Manual Re-target (after a manual move, track the new position instead of returning) | Track the new direction after manual movement |
| Invert guide pulse RA/Az (WE) / Invert guide pulse Dec/Alt (NS) | Reverse the corresponding correction direction |
| MFNavis GoTo: Max sync + GoTo iterations | Select the maximum Sync / GoTo iteration count for MFNavis mode |
| Use unaligned IMU as a provisional GoTo reference (indoor test) | Relative heading for indoor testing. It does not locate real sky targets; turn it off after testing |

Click **Apply GoTo / Guide Settings** after editing and check the result. **Pause Guide** temporarily pauses correction; use the resume button shown afterward to continue. Check target, phase, error, and correction state under GoTo / Guide Status.

During a solving failure, MFNavis continues native mount GoTo and tracking. A new solve after settling can restart fine alignment, including when Tracking Guide is off.

Under **SkySafari Mount Mode**, choose mount code, Sync, and planet-tracking options, then click **Apply SkySafari Settings**. Check that the displayed MFNavis mount type matches your equipment. **Smooth optical tracking** on the same INDI page provides mode, target, and verified equipment-profile settings, followed by save, target-center confirmation, correction start, and stop controls. Response calibration and starting correction can move the mount.

### 14.8 Locations and GPS Settings

**Path:** Web `Locations`; edit current location/time through Home's GPS edit icon (`/gps`)

![Location Management · add an observing location](assets/web/en/locations.png)

1. Open the add-location form and enter a name. Use **Lookup Coordinates** to choose a country, region, and place, or enter latitude, longitude, and elevation manually.
2. Choose decimal degrees or **Use DMS Format**. Check coordinate signs for north/south and east/west. Click **Save Location**.
3. Use **Load Location** to apply a saved location. **Set as Default** is a separate default-location choice. Use edit and delete icons to manage entries.
4. On GPS Settings, check the current coordinates, elevation, date, and UTC time, then click **Save**. **Set to Browser Date/Time** uses your browser's clock, so verify your phone or PC time first.

Saving a location and loading it as the current location are separate actions. To send location/time to the INDI mount as well, follow 14.5.

### 14.9 Equipment: register and select

**Path:** Web `Equipment`

![Equipment · telescope and eyepiece lists](assets/web/en/equipment.png)

1. Click **Add new instrument** or **Add new eyepiece**.
2. Enter name and relevant measurements: telescope aperture and focal length, eyepiece focal length and apparent field, and other applicable fields. Check units and allowed ranges, then save.
3. Select the telescope and eyepiece to use. Check the selection marker and updated magnification/field on LCD `Tools → Equipment`.
4. Use edit and delete icons to manage entries. DeepskyLog import fetches equipment for the entered username from an external service and requires internet access.

### 14.10 Network Setup

**Path:** Web `Network Setup`

![Network Setup · AP and Wi-Fi settings](assets/web/en/network.png)

| Task | Action |
|---|---|
| Change connection mode | Select AP, Client, or AP+STA under Wifi Mode |
| Configure AP | Enter AP name, IP, security, and password; choose AP+STA internet sharing and STA band preference as needed |
| Save without applying | Save Settings stores the edits while retaining the current connection |
| Apply settings | Apply & Restart → confirm; reconnect using the changed address and network |
| Register Wi-Fi | Wifi Networks → + → choose a nearby network or enter name/password → Save |
| Apply saved Wi-Fi | Adjust priorities, then use Apply Now when pending changes are shown. A network's connect button requests that connection |

Applying and restarting or switching Wi-Fi can disconnect your browser. Use the new AP name/IP if changed. AP Connected Devices lists current AP clients and also supplies the INDI network-device choices.

### 14.11 Observations: view and download

**Path:** Web `Observations`

Select an observing session to view its objects, ratings, and notes. Download icons save all observations or the selected session as **TSV**. Open it as a tab-delimited file in a spreadsheet. See 6.6 for creating detailed observations on the LCD.

### 14.12 Tools, Logs, and diagnostic captures

**Path:** Web `Tools` or `Logs`

![Tools · offline cache download and progress](assets/web/en/tools.png)

**Offline Cache Download**

Prepare star-map and catalog startup caches and survey images while internet access is available. Saved images remain available offline. Web catalog photos use POSS; SDSS provides an additional survey image.

1. Open web `Tools → Offline Cache Download`. The MFNavis device itself must have internet access. Connecting your phone to the device's AP alone does not provide an internet connection.
2. Under **Catalog images**, choose **POSS and SDSS**, **POSS only**, or **Runtime caches only**. Select **Skip runtime caches** to download images only.
3. Set **Concurrent downloads** between 1 and 10; the default is 4. Check **Free space**. A full image download can take a long time and occupy several GB; at least 6GB of free space is recommended for POSS+SDSS.
4. Click **Start download**. Only one job runs at a time. It prepares runtime caches first, then downloads the selected images.
5. Check the status and progress, refreshed about every two seconds. Expand **Recent download log** to read recent job messages.

| Display | Meaning |
|---|---|
| Stage, current object, count, and progress | Runtime caches show three build stages; image progress counts processed objects, including cached objects, failures, and coverage misses |
| Already cached | Objects that need no download in this run; saved SDSS coverage-miss records are also reused |
| Saved images | Images newly saved in this run; one object can have two images when downloading both POSS and SDSS |
| Outside survey coverage | SDSS images found to be unavailable in this run; these are not download failures |
| Failed downloads | Images that could not be downloaded; if the final state is Failed, check the log and retry |
| Elapsed and Estimated remaining | Time elapsed in the current run and an estimate from its average processing rate; the estimate changes with network conditions |

**Stop and resume:** Click **Stop** and wait for Stopping to change to Stopped. **Resume download** uses the previous scope and worker count, skipping completed files. An image interrupted during transfer is requested again. To change options, stop the job, edit the options, and click **Start download**; completed caches are still reused.

The job continues if you navigate away or close the browser. Reopen Tools to see the same job. A service restart or device reboot interrupts the job; it appears as Interrupted. Check the internet connection and click **Resume download**. Progress and elapsed time describe the new run, with existing cache counts updated after checking saved files.

**Password, backup, restore, and logs**

| Function | Instructions |
|---|---|
| Change Password | Enter current password and the new password twice. This changes both web login and that system account's SSH password |
| Download Backup File | Save a ZIP containing personal settings, observations, and observing lists |
| Upload and Restore | Choose backup → restore → confirm. Existing preferences and observations are overwritten; back up current data first |
| Logs | Pause/resume display, copy, or use Download All Logs. Save to SD saves on the device |

To collect solving diagnostics, open **Plate-solving diagnostic capture** at `/solver-capture`. Choose scene, test stage, capture contents, maximum duration, attempts, and storage limit. Click **Start recording** and verify the recording state. Add segment notes as needed, then click **Stop recording**. Recording also stops at the configured limits.

### 14.13 LiveCam

**Path:** Web `LiveCam`

![LiveCam · image processing and camera controls](assets/web/en/livecam.png)

1. Enable **Processing On**, choose Input Frame, Output, and Preview Mode, then click **Apply**. Choose a latest-frame preview or Live Stack.
2. For stacking, choose Stack Mode and frame count. Use **Reset Stack** to start a new accumulation.
3. Under **Camera Exposure / Gain**, choose exposure mode/value and gain, then click **Apply Camera**. Auto uses the same star-based exposure control as the LCD. Check actual values and status. Manual exposure is in µs and 400000µs equals 0.4 seconds.
4. Use Preview zoom, fit, and star overlays. Download the image in the selected format, or use TIFF download for supported RAW data.

Select **Soft_IR_cut** under **Color Mode** and click **Apply** to reduce red and magenta casts in the color preview. This works with both the latest frame and Live Stack. Monochrome images, downloads and LCD settings remain unchanged.

**Preprocess for solving** separately affects the solver's input. Distinguish it from preview brightness, color, and stacking changes. Exposure/gain controls are unavailable when no camera process is attached.

### Scope of this manual

This draft follows the MFNavis source in the working tree on October 10, 2026. Device-specific LCD displays, physical buttons, and responses from connected mounts require verification on actual hardware before release. Available entries can vary with hardware, language, saved equipment and observing lists, and software version.
