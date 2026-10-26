"""Small themed dialogs: confirmation, error, name prompt, collision choice."""
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk


class Dialog(Gtk.Window):
    def __init__(self, parent, title, body, buttons, on_choice, entry_text=None, extra=None):
        """buttons: list of (label, response, style) with style in ("", "suggested", "destructive")."""
        super().__init__(transient_for=parent, modal=True, resizable=False)
        self.set_title(title)
        self.add_css_class("e3k")
        self.add_css_class("e3k-dialog")
        self.on_choice = on_choice
        self.answered = False
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(14)
        box.set_margin_start(20)
        box.set_margin_end(20)
        box.set_size_request(380, -1)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("title")
        box.append(heading)
        if body:
            label = Gtk.Label(label=body, xalign=0, wrap=True)
            label.set_max_width_chars(48)
            box.append(label)
        self.entry = None
        if entry_text is not None:
            self.entry = Gtk.Entry(text=entry_text)
            self.entry.add_css_class("e3k-pathentry")
            self.entry.connect("activate", lambda *_: self._answer(buttons[0][1]))
            box.append(self.entry)
        if extra is not None:
            box.append(extra)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
        row.set_margin_top(6)
        for label, response, style in reversed(buttons):
            button = Gtk.Button(label=label)
            if style:
                button.add_css_class(style)
            button.connect("clicked", lambda _b, r=response: self._answer(r))
            row.prepend(button)
        box.append(row)
        self.set_child(box)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        self.connect("close-request", self._closed)

    def _key(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            self._answer("cancel")
            return True
        return False

    def _closed(self, *_):
        if not self.answered:
            self.answered = True
            self.on_choice("cancel", self)
        return False

    def _answer(self, response):
        if self.answered:
            return
        self.answered = True
        self.on_choice(response, self)
        self.destroy()

    def show(self):
        self.present()
        if self.entry is not None:
            self.entry.grab_focus()
            text = self.entry.get_text()
            stem = text.rsplit(".", 1)[0] if "." in text[1:] else text
            self.entry.select_region(0, len(stem))


def confirm(parent, title, body, ok_label, callback, destructive=False):
    Dialog(
        parent, title, body,
        [(ok_label, "ok", "destructive" if destructive else "suggested"), ("Cancel", "cancel", "")],
        lambda response, _d: callback(response == "ok"),
    ).show()


def error(parent, title, body):
    Dialog(parent, title, body, [("OK", "ok", "suggested")], lambda *_: None).show()


def ask_name(parent, title, body, initial, callback):
    def choice(response, dialog):
        if response == "ok":
            callback(dialog.entry.get_text().strip())
    Dialog(parent, title, body, [("Create", "ok", "suggested"), ("Cancel", "cancel", "")], choice, entry_text=initial).show()


def ask_password(parent, archive_name, wrong, callback):
    """callback(password) with the typed text, or None when cancelled."""
    def choice(response, dialog):
        text = dialog.entry.get_text() if response == "ok" else ""
        callback(text or None)
    body = (
        "Wrong password, try again." if wrong
        else f"\u201c{archive_name}\u201d is password protected."
    )
    dialog = Dialog(
        parent, "Enter password", body,
        [("Extract", "ok", "suggested"), ("Skip", "cancel", "")],
        choice, entry_text="",
    )
    dialog.entry.set_visibility(False)
    dialog.entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
    dialog.entry.set_placeholder_text("Password")
    dialog.show()
    return dialog


def collision(parent, name, is_dir, callback):
    """callback(choice in replace|keep|skip|cancel, apply_to_all)."""
    check = Gtk.CheckButton(label="Do the same for the remaining conflicts")
    kind = "folder" if is_dir else "file"
    body = (
        f"A {kind} named \u201c{name}\u201d already exists in the destination."
        + (" Replacing merges the two folders." if is_dir else "")
    )
    buttons = [
        ("Replace", "replace", "destructive"),
        ("Keep both", "keep", "suggested"),
        ("Skip", "skip", ""),
        ("Cancel", "cancel", ""),
    ]
    Dialog(
        parent, f"{kind.capitalize()} already exists", body, buttons,
        lambda response, _d: callback(response, check.get_active()),
        extra=check,
    ).show()


def ask_description(parent, name, current, callback):
    """One-line description for an entry; empty text clears it."""
    def choice(response, dialog):
        if response == "ok":
            callback(dialog.entry.get_text().strip())
        elif response == "clear":
            callback("")
    buttons = [("Save", "ok", "suggested")]
    if current:
        buttons.append(("Clear", "clear", "destructive"))
    buttons.append(("Cancel", "cancel", ""))
    dialog = Dialog(parent, "Describe", f"What is \u201c{name}\u201d?", buttons, choice, entry_text=current or "")
    dialog.entry.set_placeholder_text("One line, shown next to the name")
    dialog.show()
    if current:
        dialog.entry.select_region(0, -1)
