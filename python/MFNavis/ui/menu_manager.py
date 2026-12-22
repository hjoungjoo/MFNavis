import time
import os
from typing import Union
from PIL import Image
from PiFinder import utils
from PiFinder.operation_errors import requires_error_dialog
from PiFinder.ui.base import UIModule
from PiFinder.ui.chart import UIChart
from PiFinder.ui import callbacks, menu_structure
from PiFinder.ui.object_details import UIObjectDetails
from PiFinder.displays import DisplayBase
from PiFinder.ui.text_menu import UITextMenu
from PiFinder.ui.operation_error import UIOperationError
from PiFinder.keyboard_interface import KeyboardInterface
from PiFinder.ui.marking_menus import (
    MarkingMenu,
    MarkingMenuOption,
    render_marking_menu,
)


def collect_preloads() -> list[dict]:
    """
    Returns a list of modules to preload
    """
    preload_modules = []
    stack = [menu_structure.pifinder_menu]
    while stack:
        menu_item = stack.pop()
        menu_item["foo"] = "Bar"
        for k, v in menu_item.items():
            if isinstance(v, dict):
                stack.append(v)
                break
            elif isinstance(v, list):
                stack.extend(v)
            elif k == "preload" and v is True:
                preload_modules.append(menu_item)
    return preload_modules


def find_menu_by_label(label: str):
    """
    Returns the FIRST instance of a menu dict
    with the specified key.  labels in the menu
    struct should be unique.

    Returns None is not found
    """
    stack = [menu_structure.pifinder_menu]
    while stack:
        menu_item = stack.pop()
        for k, v in menu_item.items():
            if isinstance(v, dict):
                stack.append(v)
                break
            elif isinstance(v, list):
                stack.extend(v)
            elif k == "label" and v == label:
                return menu_item
    return None


# Menus that only make sense while the INDI mount-control process is running.
INDI_MENU_LABELS = (
    "indi_actions",
    "indi_goto_type",
    "indi_tracking",
    "indi_settings",
    "indi_multi",
    "indi_backlash",
)

# Entries dyn_menu_indi() has taken out, as {label: (parent_items, index,
# entry)}. The menu tree is module-level state shared by every MenuManager in
# the process, so pruning has to be undoable: tests build several managers in
# one interpreter, and dropping the entries permanently would leave later
# managers with a tree that silently lost its INDI modules.
_pruned_indi_entries: dict[str, tuple[list, int, dict]] = {}


def _find_parent_items(label: str):
    """
    Return (items_list, index) for the entry carrying `label`.

    Unlike find_menu_by_label(), which hands back the entry itself, this finds
    the list that holds it -- pruning needs the container, not the child.
    """
    stack = [menu_structure.pifinder_menu]
    while stack:
        node = stack.pop()
        items = node.get("items")
        if not isinstance(items, list):
            continue
        for index, child in enumerate(items):
            if isinstance(child, dict) and child.get("label") == label:
                return items, index
        stack.extend(child for child in items if isinstance(child, dict))
    return None


def dyn_menu_indi(cfg):
    """
    Show the INDI menus only while Mount Control is on.

    Without that option the mount-control process is never started (see
    main.py) and every command answers "Mount Control Off" (see
    _send_mount_control), so the entries are actions the hardware cannot
    perform. Mount Type stays put -- it also feeds pos_server and telemetry,
    which run with no mount attached.

    Toggling the option restarts PiFinder, so running this once per
    MenuManager is enough to keep the tree in step.
    """
    enabled = cfg.get_option("mount_control", False)
    # Undo removals in reverse order so sibling indices are valid again.
    for label in reversed(INDI_MENU_LABELS) if enabled else INDI_MENU_LABELS:
        if enabled:
            cached = _pruned_indi_entries.pop(label, None)
            if cached is not None:
                items, index, entry = cached
                items.insert(min(index, len(items)), entry)
        elif label not in _pruned_indi_entries:
            found = _find_parent_items(label)
            if found is not None:
                items, index = found
                _pruned_indi_entries[label] = (items, index, items.pop(index))


def dyn_menu_equipment(cfg):
    """
    Add's equipment related menus to the menu tree
    these are hidden under the equipment ui menu object
    """
    equipment_menu_item = find_menu_by_label("equipment")

    eyepiece_menu_items = []
    for eyepiece in cfg.equipment.eyepieces:
        eyepiece_menu_items.append(
            {
                "name": f"{eyepiece.focal_length_mm}mm {eyepiece.name}",
                "value": eyepiece,
            }
        )

    eyepiece_menu = {
        "name": _("Eyepiece"),
        "class": UITextMenu,
        "select": "single",
        "label": "select_eyepiece",
        "config_option": "equipment.active_eyepiece",
        "items": eyepiece_menu_items,
    }

    # Loop over telescopes
    telescope_menu_items = []
    for telescope in cfg.equipment.telescopes:
        telescope_menu_items.append(
            {
                "name": telescope.name,
                "value": telescope,
            }
        )

    telescope_menu = {
        "name": _("Telescope"),
        "class": UITextMenu,
        "select": "single",
        "label": "select_telescope",
        "config_option": "equipment.active_telescope",
        # Each telescope keeps its own alignment point.
        "post_callback": callbacks.apply_target_pixel,
        "items": telescope_menu_items,
    }

    equipment_menu_item["items"] = [telescope_menu, eyepiece_menu]


class MenuManager:
    def __init__(
        self,
        display_class: DisplayBase,
        camera_image,
        shared_state,
        command_queues,
        config_object,
        catalogs,
    ):
        self.display_class = display_class
        display_class.colors.configure(config_object)
        self.shared_state = shared_state
        self.ui_state = shared_state.ui_state()
        self.camera_image = camera_image
        self.command_queues = command_queues
        self.config_object = config_object
        self.catalogs = catalogs

        # stack switch anim stuff
        self._stack_anim_counter: float = 0
        self._stack_anim_direction: int = 0

        self.stack: list[UIModule] = []
        self.error_dialog: Union[UIOperationError, None] = None
        self.add_to_stack(menu_structure.pifinder_menu)

        self.marking_menu_stack: list[MarkingMenu] = []
        self.marking_menu_bg: Union[Image.Image, None] = None
        # Radial marking-menu radius, scaled from the 128-panel value (39) so
        # the curved option labels (laid out in fonts.large, which is wider on
        # the 176 panel) stay inside their pie slices on any resolution.
        self.marking_menu_radius = round(self.display_class.resX * 39 / 128)

        # This will be populated if we are in 'help' mode
        self.help_images: Union[None, list[Image.Image]] = None
        self.help_image_index = 0

        # screenshot stuff
        root_dir = str(utils.data_dir)
        self.ss_path = os.path.join(root_dir, "screenshots")
        self.ss_count = 0

        dyn_menu_equipment(self.config_object)
        # Before preload_modules(), so a disabled INDI never gets instantiated.
        dyn_menu_indi(self.config_object)
        self.preload_modules()

    def screenshot_path(self):
        self.ss_count += 1
        filename = f"{self.stack[-1].__uuid__}_{self.ss_count :0>3}_{self.stack[-1].title.replace('/','-')}"
        return os.path.join(self.ss_path, filename + ".png")

    def remove_from_stack(self) -> None:
        if len(self.stack) > 1:
            self._stack_top_image = self.stack[-1].screen.copy()
            self.stack[-1].inactive()
            self.stack.pop()
            self.stack[-1].active()
            self._stack_anim_counter = time.time() + self.config_object.get_option(
                "menu_anim_speed", 0
            )
            self._stack_anim_direction = 1

    def preload_modules(self) -> None:
        """
        Loads any modules that need a bit of extra time
        like chart, so they are ready to go
        """
        for module_def in collect_preloads():
            print(f"Preloading: {module_def['class']}")
            module_def["state"] = module_def["class"](
                display_class=self.display_class,
                camera_image=self.camera_image,
                shared_state=self.shared_state,
                command_queues=self.command_queues,
                config_object=self.config_object,
                catalogs=self.catalogs,
                item_definition=module_def,
                add_to_stack=self.add_to_stack,
                remove_from_stack=self.remove_from_stack,
                jump_to_label=self.jump_to_label,
            )

    def add_to_stack(self, item: dict) -> None:
        """
        Adds a new module to the stack by creating
        a new instance of the specified class, passing
        in all the required UI Module arguments + the
        item dict
        """
        if self.stack:
            self.stack[-1].covered()
        if item.get("state") is not None:
            self.stack[-1].inactive()
            self.stack.append(item["state"])
        else:
            self.stack.append(
                item["class"](
                    display_class=self.display_class,
                    camera_image=self.camera_image,
                    shared_state=self.shared_state,
                    command_queues=self.command_queues,
                    config_object=self.config_object,
                    catalogs=self.catalogs,
                    item_definition=item,
                    add_to_stack=self.add_to_stack,
                    remove_from_stack=self.remove_from_stack,
                    jump_to_label=self.jump_to_label,
                )
            )
            if item.get("stateful", False):
                item["state"] = self.stack[-1]

        self.stack[-1].show_overlay = self.show_overlay
        self.stack[-1].active()
        if len(self.stack) > 1:
            self._stack_anim_counter = time.time() + self.config_object.get_option(
                "menu_anim_speed", 0
            )
            self._stack_anim_direction = -1

    def message(self, message: str, timeout: float) -> None:
        self.stack[-1].message(message, timeout)

    _overlay: Image.Image | None = None
    _overlay_until = 0.0

    @property
    def overlay_active(self):
        return self._overlay is not None or self.error_dialog is not None

    def show_overlay(self, layer: Image.Image, timeout: float) -> None:
        if self.error_dialog is not None:
            return
        self._overlay = layer
        self._overlay_until = time.monotonic() + timeout
        self.ui_state.set_message_timeout(time.time() + timeout)
        self.invalidate_output()
        self._redraw_overlay()

    def _redraw_overlay(self):
        if self.help_images is not None:
            self.update_screen(self.help_images[self.help_image_index])
        elif self.marking_menu_stack:
            self.display_marking_menu()
        else:
            self.update_screen(self.stack[-1].screen)

    def dismiss_overlay(self):
        if self._overlay is None:
            return
        self._overlay = None
        self.ui_state.set_message_timeout(0)
        self.invalidate_output()
        # Help and marking menus don't have a regular redraw loop.
        if self.error_dialog is None and (
            self.help_images is not None or self.marking_menu_stack
        ):
            self._redraw_overlay()

    def show_error(self, error) -> None:
        if not requires_error_dialog(error):
            return
        if self.error_dialog is None:
            self.stack[-1]._guide_stop_motion_if_active()
            self.error_dialog = UIOperationError(
                self.display_class,
                self.camera_image,
                self.shared_state,
                self.command_queues,
                self.config_object,
                self.catalogs,
            )
        self.error_dialog.add_error(error)
        # Errors outrank transient speed/settings messages.
        self.dismiss_overlay()

    def consume_error_key(self, keycode) -> bool:
        if self.error_dialog is None:
            return False
        if keycode in {
            KeyboardInterface.RIGHT,
            KeyboardInterface.LEFT,
            KeyboardInterface.SQUARE,
        }:
            self.error_dialog = None
            self._stack_anim_counter = 0
            if self.help_images is not None:
                self.update_screen(self.help_images[self.help_image_index])
            elif self.marking_menu_stack:
                self.display_marking_menu()
            else:
                self.update()
        elif keycode == KeyboardInterface.UP:
            self.error_dialog.key_up()
        elif keycode == KeyboardInterface.DOWN:
            self.error_dialog.key_down()
        return True

    def jump_to_label(self, label: str) -> None:
        # Reuse the existing screen on repeated object pushes or Align calls.
        if label in {"recent", "align"}:
            for stack_index, ui_module in enumerate(self.stack):
                if ui_module.item_definition.get("label", "") == label:
                    for discarded in reversed(self.stack[stack_index + 1 :]):
                        discarded.covered()
                    self.stack = self.stack[: stack_index + 1]
                    self.stack[-1].active()
                    return
        # either this is not a special case, or we didn't find
        # the label already in the stack
        menu_to_jump = find_menu_by_label(label)
        if menu_to_jump is not None:
            self.add_to_stack(menu_to_jump)

    def exit_marking_menu(self):
        """
        Do any cleanup related to exiting the marking
        menu system
        """
        self.marking_menu_bg = None
        self.marking_menu_stack = []

    def display_marking_menu(self):
        """
        Called to display the marking menu
        """
        if self.marking_menu_bg is None:
            # Grab current screen to re-use as background of
            # all marking menus
            self.marking_menu_bg = self.stack[-1].screen.copy()
        if self.marking_menu_stack != []:
            marking_menu_image = render_marking_menu(
                self.marking_menu_bg.copy(),
                self.marking_menu_stack[-1],
                self.display_class,
                self.marking_menu_radius,
            )
            self.update_screen(marking_menu_image)

    def flash_marking_menu_option(self, option: MarkingMenuOption) -> None:
        assert self.marking_menu_bg is not None, ""
        marking_menu_image = render_marking_menu(
            self.marking_menu_bg.copy(),
            self.marking_menu_stack[-1],
            self.display_class,
            self.marking_menu_radius,
            option,
        )
        self.update_screen(marking_menu_image)
        # Hold this frame until the next menu refresh, without blocking keys
        # or motion keepalives. A page change invalidates the deadline.
        self._next_output = time.monotonic() + 0.15

    adaptive_output = False
    output_idle = False
    _last_pixels = None
    _next_output = 0.0

    def invalidate_output(self):
        self._last_pixels = None
        self._next_output = 0.0

    def update(self) -> None:
        if self._overlay is not None and time.monotonic() >= self._overlay_until:
            self.dismiss_overlay()
        if self.error_dialog is not None:
            self.error_dialog.update()
            self.ui_state.set_message_timeout(0)
            self.update_screen(self.error_dialog.screen)
            return
        self.stack[-1]._guide_send_motion_keepalive()

        if self.help_images is not None:
            # We are in help mode, just chill...
            return

        if self.marking_menu_stack != []:
            # We are displaying a marking menu... chill
            return

        if self.adaptive_output:
            page = self.stack[-1]
            now = time.monotonic()
            if page is not getattr(self, "_last_page", None):
                self.invalidate_output()
                self._last_page = page
            if self._stack_anim_counter <= time.time():
                if now < self._next_output:
                    return
                # Never gate input dispatch or guide keepalives on a render.
                interval = 0 if getattr(page, "image_output", False) else 0.1
                self._next_output = now + (0.5 if self.output_idle else interval)
        # Business as usual, update the module at the top of the stack
        self.stack[-1].update()
        self.stack[-1]._guide_send_motion_keepalive()

        # are we animating?
        if self._stack_anim_counter > time.time():
            if self._stack_anim_direction == 1:
                # backing out....
                top_image = self._stack_top_image
                bottom_image = self.stack[-1].screen
                top_pos = int(
                    (
                        self.display_class.resolution[0]
                        / self.config_object.get_option("menu_anim_speed", 0)
                    )
                    * (
                        self.config_object.get_option("menu_anim_speed", 0)
                        - (self._stack_anim_counter - time.time())
                    )
                )
            else:
                top_image = self.stack[-1].screen
                bottom_image = self.stack[-2].screen
                top_pos = int(
                    (
                        self.display_class.resolution[0]
                        / self.config_object.get_option("menu_anim_speed", 0)
                    )
                    * (self._stack_anim_counter - time.time())
                )
            bottom_image.paste(top_image, (top_pos, 0))

            self.update_screen(bottom_image)
        else:
            self.update_screen(self.stack[-1].screen)

    def update_screen(self, screen_image: Image.Image) -> None:
        """
        Put an image on the display
        """
        if self._overlay is not None and self.error_dialog is None:
            screen_image = screen_image.copy()
            screen_image.paste(self._overlay, mask=self._overlay)
        screen_to_display = screen_image.convert(self.display_class.device.mode)

        # Always update the logical UI state so the API reflects the current stack top,
        # even while a visual message popup is displayed.
        if self.shared_state:
            self.shared_state.set_current_ui_state(self.serialize_current_ui_state())

        if self.adaptive_output:
            pixels = screen_to_display.tobytes()
            if pixels == self._last_pixels:
                return
            self._last_pixels = pixels
        self.display_class.device.display(screen_to_display)

        if self.shared_state:
            self.shared_state.set_screen(screen_to_display)

    def key_number(self, number):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if number == 5 and isinstance(self.stack[-1], UIChart):
            return self.key_goto()
        self.stack[-1].key_number(number)

    def key_number_press(self, number):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if number == 5 and isinstance(self.stack[-1], UIChart):
            return self.key_goto()
        self.stack[-1].key_number_press(number)

    def key_number_release(self, number):
        if self.help_images is not None:
            return

        self.stack[-1].key_number_release(number)

    def key_goto(self):
        if self.help_images is None and not self.marking_menu_stack:
            self.stack[-1].key_goto()

    def key_align(self):
        self.help_images = None
        self.exit_marking_menu()
        self.jump_to_label("align")

    def key_text(self, char: str):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        self.stack[-1].key_text(char)

    def key_text_press(self, char: str):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        self.stack[-1].key_text_press(char)

    def key_text_release(self, char: str):
        if self.help_images is not None:
            return

        self.stack[-1].key_text_release(char)

    def key_plus(self):
        self.stack[-1].key_plus()

    def key_minus(self):
        self.stack[-1].key_minus()

    def key_long_square(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if self.marking_menu_stack == []:
            if self.stack[-1].marking_menu is not None:
                self.marking_menu_stack.append(self.stack[-1].marking_menu)
        else:
            self.exit_marking_menu()

        if self.marking_menu_stack != []:
            self.display_marking_menu()

    def key_square(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if self.marking_menu_stack != []:
            self.marking_menu_stack.pop()
            if self.marking_menu_stack == []:
                # Make sure we clean up
                self.exit_marking_menu()
            self.update()
            return

        self.stack[-1].key_square()

    def key_long_up(self):
        pass

    def key_long_down(self):
        pass

    def key_long_right(self):
        # jump to recent objects
        if self.stack[-1].item_definition.get("label") != "object_details":
            recent_list = self.ui_state.recent_list()
            if len(recent_list) > 0:
                object_item_definition = {
                    "name": recent_list[-1].display_name,
                    "class": UIObjectDetails,
                    "object_list": recent_list,
                    "object": recent_list[-1],
                    "label": "object_details",
                }
                self.add_to_stack(object_item_definition)

    def key_long_left(self):
        """
        Return to top of menu
        """
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()

        if self.marking_menu_stack:
            self.exit_marking_menu()

        self.stack[-1].inactive()
        self.stack = self.stack[:1]
        self.stack[0].active()

    def key_left(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return

        if self.marking_menu_stack != []:
            self.mm_select(self.marking_menu_stack[-1].left)
        else:
            # always send through to currently active UIModule
            # default handler just returns True, can be
            # overrided by UIModule to perform some action before
            # being unloaded, or return False to prevent unload
            if self.stack[-1].key_left():
                self.stack[-1].inactive()
                self.remove_from_stack()

    def key_up(self):
        if self.help_images is not None:
            self.help_image_index = (
                self.help_image_index - 1 if self.help_image_index > 0 else 0
            )
            self.update_screen(self.help_images[self.help_image_index])
            return

        if self.marking_menu_stack != []:
            self.mm_select(self.marking_menu_stack[-1].up)
            return

        self.stack[-1].key_up()

    def key_down(self):
        if self.help_images is not None:
            self.help_image_index = (
                self.help_image_index + 1
                if self.help_image_index < len(self.help_images) - 1
                else len(self.help_images) - 1
            )
            self.update_screen(self.help_images[self.help_image_index])
            return
        if self.marking_menu_stack != []:
            self.mm_select(self.marking_menu_stack[-1].down)
        else:
            self.stack[-1].key_down()

    def key_right(self):
        if self.help_images is not None:
            # Exit help
            self.help_images = None
            self.update()
            return
        if self.marking_menu_stack != []:
            self.mm_select(self.marking_menu_stack[-1].right)
        else:
            self.stack[-1].key_right()

    def mm_select(self, selected_item):
        if selected_item.label == "" or not selected_item.enabled:
            # Just bail out for non active menu items
            return

        self.flash_marking_menu_option(selected_item)

        if type(selected_item.callback) is MarkingMenu:
            self.marking_menu_stack.append(selected_item.callback)
            self.display_marking_menu()
        elif selected_item.label == "HELP":  # TODO: This needs to be changed for I18N
            self.exit_marking_menu()
            self.help_images = self.stack[-1].help()
            if self.help_images is not None:
                self.help_image_index = 0
                self.update_screen(self.help_images[0])
        elif selected_item.menu_jump is not None:
            self.exit_marking_menu()
            self.jump_to_label(selected_item.menu_jump)
        else:
            try:
                if (
                    selected_item.callback(self.marking_menu_stack[-1], selected_item)
                    is True
                ):
                    # Exit marking menu
                    self.exit_marking_menu()
                    self.update()
            except BaseException:
                print(selected_item)
                print(selected_item.callback)
                print(self.marking_menu_stack)
                raise

    def serialize_current_ui_state(self) -> dict:
        """
        Serializes the current UI state for inter-process communication
        """
        if self.error_dialog is not None:
            return self.error_dialog.serialize_ui_state()
        if not self.stack:
            return {"error": "No active UI items"}

        try:
            # Get the currently active UI item (top of stack)
            current_ui = self.stack[-1]
            ui_type = type(current_ui).__name__

            response = {
                "ui_type": ui_type,
                "title": getattr(current_ui, "title", "Unknown"),
            }

            # Check if marking menu is active
            if self.marking_menu_stack:
                response["ui_type"] = "UIMarkingMenu"
                response["marking_menu_active"] = True

                # Get current marking menu options
                current_marking_menu = self.marking_menu_stack[-1]
                response["marking_menu_options"] = {
                    "up": {
                        "label": current_marking_menu.up.label,
                        "enabled": current_marking_menu.up.enabled,
                        "selected": current_marking_menu.up.selected,
                    },
                    "down": {
                        "label": current_marking_menu.down.label,
                        "enabled": current_marking_menu.down.enabled,
                        "selected": current_marking_menu.down.selected,
                    },
                    "left": {
                        "label": current_marking_menu.left.label,
                        "enabled": current_marking_menu.left.enabled,
                        "selected": current_marking_menu.left.selected,
                    },
                    "right": {
                        "label": current_marking_menu.right.label,
                        "enabled": current_marking_menu.right.enabled,
                        "selected": current_marking_menu.right.selected,
                    },
                }

                # Include the underlying UI state as well
                response["underlying_ui_type"] = ui_type
                response["underlying_title"] = getattr(current_ui, "title", "Unknown")
                if hasattr(current_ui, "serialize_ui_state"):
                    underlying_state = current_ui.serialize_ui_state()
                    response["underlying_ui_state"] = underlying_state
            else:
                response["marking_menu_active"] = False
                # Get type-specific state using the UI module's serialization method
                if hasattr(current_ui, "serialize_ui_state"):
                    response.update(current_ui.serialize_ui_state())

            return response
        except Exception as e:
            return {"error": f"Failed to serialize UI state: {str(e)}"}
