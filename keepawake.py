#!/usr/bin/env python3
"""KeepAwake: keeps the PC awake for a chosen time, from a tray icon or a panel widget.

Pick a duration and screen blanking, screen locking and automatic sleep are blocked
until the time runs out (or you turn it off).

How it works: it asks the desktop (over the user's *session* D-Bus) to inhibit
power management and the screen saver. Both locks are tied to this process, so
if the app exits or crashes the desktop releases them automatically.

Two ways to show it ("Show as" in the right-click menu, or `keepawake mode ...`):
  tray    a system-tray icon (default)
  widget  the "Keep Awake" Plasma panel widget in ./plasmoid; the tray icon is hidden
Only one is ever shown: choosing a mode adds or removes the widget on your panel for you.

Command line (the widget uses these; they talk to the running app):
  keepawake                   start the app
  keepawake start MINUTES|inf start (or restart) keeping awake
  keepawake stop              stop keeping awake
  keepawake status            prints "off", "on inf" or "on SECONDS_LEFT"
  keepawake mode tray|widget  choose how it is shown
  keepawake 90                same as `keepawake start 90`

No network access, no subprocesses. Files used, all small and local:
  $XDG_RUNTIME_DIR/keepawake.lock   stops a second copy from starting
  $XDG_RUNTIME_DIR/keepawake.sock   control socket for the commands above (user only)
  $XDG_RUNTIME_DIR/keepawake.state  current state, refreshed every second, for the widget
  ~/.config/KeepAwake/              the chosen "Show as" mode
Dependencies: PyQt6 only.
"""

import os
import signal
import socket
import sys
import time

# ---- Control channel client ---------------------------------------------------
# Standard library only and run before PyQt is imported, so `keepawake stop` and
# `keepawake status` (which the widget may call often) start in milliseconds.

_RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR")
CONTROL_SOCKET = os.path.join(_RUNTIME_DIR, "keepawake.sock") if _RUNTIME_DIR else None
STATE_FILE = os.path.join(_RUNTIME_DIR, "keepawake.state") if _RUNTIME_DIR else None


def send_control(command: str, timeout: float = 2.0) -> str | None:
    """Send one line to a running KeepAwake and return its one-line reply, or None
    if no instance is listening."""
    if not CONTROL_SOCKET:
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(CONTROL_SOCKET)
        s.sendall(command.encode() + b"\n")
        with s.makefile("r") as f:
            return f.readline().strip()
    except OSError:
        return None
    finally:
        s.close()


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] in (
        "start", "stop", "status", "mode"):
    _reply = send_control(" ".join(sys.argv[1:]))
    if _reply is not None:
        print(_reply)
        sys.exit(1 if _reply.startswith("error") else 0)
    if sys.argv[1] in ("stop", "status"):  # nothing running, so nothing to stop or ask
        print("off")
        sys.exit(0)
    # "start" and "mode" with no running app fall through to the code below.

from PyQt6.QtCore import (QLockFile, QMetaType, QPointF, QRectF, QSettings, Qt,
                          QTimer)
from PyQt6.QtDBus import (QDBusArgument, QDBusConnection, QDBusInterface,
                          QDBusMessage, QDBusUnixFileDescriptor)
from PyQt6.QtGui import (QAction, QActionGroup, QColor, QFont, QFontMetrics, QIcon,
                         QPainter, QPen, QPixmap)
from PyQt6.QtNetwork import QLocalServer
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QSystemTrayIcon

APP_NAME = "KeepAwake"
REASON = "Keep awake requested by the user via the KeepAwake tray app"

# (menu label, seconds); None means "until turned off".
DURATIONS = [
    ("15 minutes", 15 * 60),
    ("30 minutes", 30 * 60),
    ("1 hour", 60 * 60),
    ("2 hours", 2 * 60 * 60),
    ("4 hours", 4 * 60 * 60),
    ("8 hours", 8 * 60 * 60),
    ("Indefinitely", None),
]
MAX_CUSTOM_MINUTES = 7 * 24 * 60  # one week

# How KeepAwake is shown: setting value -> menu label.
MODES = {"tray": "Tray icon", "widget": "Panel widget"}

# Desktop services that honour "stay awake" requests: (service, path, interface).
# KDE Plasma provides both; GNOME/others provide at least the ScreenSaver one.
INHIBIT_SERVICES = [
    ("org.freedesktop.PowerManagement", "/org/freedesktop/PowerManagement/Inhibit",
     "org.freedesktop.PowerManagement.Inhibit"),
    ("org.freedesktop.ScreenSaver", "/ScreenSaver", "org.freedesktop.ScreenSaver"),
]

ICON_H = 64          # icon is drawn 64x64 and scaled down by the tray
TEXT_COLOUR = QColor("#1e1e1e")  # dark text on the amber disc
ACTIVE_COLOUR = QColor("#e8a33d")
IDLE_COLOUR = QColor("#9aa0a6")


# Plasma panel scripts (run inside plasmashell through its D-Bus scripting API). They
# print a status word so we know whether the widget really ended up on a panel.
_JS_ENSURE_WIDGET = """
var found = false, tray = null, ps = panels();
for (var i = 0; i < ps.length; i++) {
    var ws = ps[i].widgets();
    for (var j = 0; j < ws.length; j++) {
        if (ws[j].type === "org.keepawake.widget") found = true;
        if (ws[j].type === "org.kde.plasma.systemtray" && tray === null)
            tray = {panel: ps[i], index: ws[j].index};
    }
}
if (found) {
    print("ok present");
} else if (ps.length === 0) {
    print("error no panel");
} else {
    var target = tray ? tray.panel : ps[0];
    var w = target.addWidget("org.keepawake.widget");
    if (tray) { try { w.index = tray.index; } catch (e) {} }  // just left of the tray
    print("ok added");
}
"""

_JS_REMOVE_WIDGET = """
var removed = 0, ps = panels();
for (var i = 0; i < ps.length; i++) {
    var ws = ps[i].widgets();
    for (var j = 0; j < ws.length; j++) {
        if (ws[j].type === "org.keepawake.widget") { ws[j].remove(); removed++; }
    }
}
print("ok removed " + removed);
"""


def run_plasma_script(script: str) -> bool:
    """Run a script in plasmashell; True only if it reported success ("ok ...")."""
    proxy = QDBusInterface("org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell",
                           QDBusConnection.sessionBus())
    if not proxy.isValid():
        return False
    reply = proxy.call("evaluateScript", script)
    if reply.type() != QDBusMessage.MessageType.ReplyMessage:
        return False
    args = reply.arguments()
    return bool(args) and str(args[0]).strip().startswith("ok")


def _draw_cup(p: QPainter, colour: QColor, filled: bool, cx: float, cy: float,
              scale: float) -> None:
    """Draw the coffee cup (handle, body, saucer) centred on (cx, cy)."""
    p.save()
    p.translate(cx, cy)
    p.scale(scale, scale)
    p.translate(-31, -42)  # centre of the cup's x 6..56, y 26..58 bounding box
    p.setPen(QPen(colour, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawArc(QRectF(40, 28, 16, 18), -90 * 16, 180 * 16)  # handle
    p.setBrush(colour if filled else Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(10, 26, 36, 28), 6, 6)  # body
    p.drawLine(QPointF(6, 58), QPointF(50, 58))  # saucer
    p.restore()


def short_label(seconds: int) -> str:
    """Time left in 1-3 characters, so it stays readable in the tray's small square
    slot: minutes under an hour ("45"), otherwise hours ("2h")."""
    seconds = max(seconds, 0)
    if seconds < 3600:
        return str(max(1, min(59, -(-seconds // 60))))  # round up, never "0"
    return f"{-(-seconds // 3600)}h"


def make_icon(active: bool, label: str = "") -> QIcon:
    """Idle: a plain grey cup. Active: a solid amber disc holding `label` (the time
    left). The tray draws icons in a small square, so a wider icon would just be
    shrunk and become unreadable; use the panel widget for a roomier display."""
    pm = QPixmap(ICON_H, ICON_H)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

    if active and label:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ACTIVE_COLOUR)
        p.drawEllipse(QRectF(2, 2, ICON_H - 4, ICON_H - 4))
        font = QFont()
        font.setBold(True)
        size = 44
        font.setPixelSize(size)
        while size > 14 and QFontMetrics(font).horizontalAdvance(label) > 46:
            size -= 2  # long labels (e.g. "168h") shrink to fit the disc
            font.setPixelSize(size)
        p.setFont(font)
        p.setPen(TEXT_COLOUR)
        p.drawText(QRectF(0, 0, ICON_H, ICON_H), int(Qt.AlignmentFlag.AlignCenter), label)
    else:
        colour = ACTIVE_COLOUR if active else IDLE_COLOUR
        _draw_cup(p, colour, active, ICON_H / 2, ICON_H / 2, 1.1)
    p.end()
    return QIcon(pm)


class Inhibitor:
    """Holds the "stay awake" requests on the session bus."""

    def __init__(self) -> None:
        self.bus = QDBusConnection.sessionBus()
        self.system_bus = QDBusConnection.systemBus()
        self.cookies: list[tuple[QDBusInterface, int]] = []
        # systemd-logind lock: held as an open file descriptor; closing it releases.
        self.logind_fd: QDBusUnixFileDescriptor | None = None

    @property
    def active(self) -> bool:
        return bool(self.cookies) or self.logind_fd is not None

    def acquire(self) -> bool:
        """Returns True if at least one service accepted the request.

        If the locks are already held, keep them. Releasing and re-taking them on
        every click makes KDE queue a fresh approval prompt each time.
        """
        if self.active:
            return True
        for service, path, iface in INHIBIT_SERVICES:
            proxy = QDBusInterface(service, path, iface, self.bus)
            if not proxy.isValid():
                continue
            reply = proxy.call("Inhibit", APP_NAME, REASON)
            if reply.type() != QDBusMessage.MessageType.ReplyMessage:
                continue
            args = reply.arguments()
            if args:
                self.cookies.append((proxy, int(args[0])))
        self._acquire_logind()
        return self.active

    def _acquire_logind(self) -> None:
        """Ask systemd-logind to block idle actions and sleep (works on any desktop)."""
        proxy = QDBusInterface("org.freedesktop.login1", "/org/freedesktop/login1",
                               "org.freedesktop.login1.Manager", self.system_bus)
        if not proxy.isValid():
            return
        reply = proxy.call("Inhibit", "idle:sleep", APP_NAME, REASON, "block")
        if reply.type() != QDBusMessage.MessageType.ReplyMessage:
            return
        args = reply.arguments()
        if args and isinstance(args[0], QDBusUnixFileDescriptor) and args[0].isValid():
            self.logind_fd = args[0]

    def release(self) -> None:
        for proxy, cookie in self.cookies:
            # The cookie must go back as an unsigned 32-bit int ("u"). A plain Python
            # int is sent as signed ("i"), which KDE rejects ("no slot matched"),
            # leaving the lock held until this process exits.
            arg = QDBusArgument(cookie, QMetaType.Type.UInt.value)
            reply = proxy.call("UnInhibit", arg)
            if reply.type() == QDBusMessage.MessageType.ErrorMessage:
                print(f"UnInhibit failed: {reply.errorMessage()}", file=sys.stderr)
        self.cookies.clear()
        self.logind_fd = None  # dropping the last reference closes the fd


def fmt_remaining(seconds: int) -> str:
    h, rem = divmod(max(seconds, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_start(arg: str) -> tuple[bool, int | None]:
    """Parse "MINUTES" or "inf". Returns (ok, seconds); seconds None = indefinitely."""
    if arg.lower() in ("inf", "indefinite", "indefinitely", "forever"):
        return True, None
    try:
        minutes = int(arg)
    except ValueError:
        return False, None
    if 1 <= minutes <= MAX_CUSTOM_MINUTES:
        return True, minutes * 60
    return False, None


def load_mode(settings: QSettings) -> str:
    mode = str(settings.value("mode", "tray"))
    return mode if mode in MODES else "tray"


class TrayApp:
    def __init__(self, app: QApplication, settings: QSettings) -> None:
        self.app = app
        self.settings = settings
        self.mode = load_mode(settings)
        self.inhibitor = Inhibitor()
        self.deadline: float | None = None  # time.monotonic() value, None = indefinite
        self.step: int | None = None  # index into DURATIONS for click-cycling
        self._shown_label: str | None = None  # what the current tray icon displays

        self.tray = QSystemTrayIcon(make_icon(False))
        self.menu = QMenu()
        self.mode_actions: dict[str, QAction] = {}
        self._build_menu()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)

        # Control socket: lets `keepawake start/stop/status/mode` (and the panel
        # widget) drive this running instance.
        self.server: QLocalServer | None = None
        if CONTROL_SOCKET:
            self.server = QLocalServer()
            self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
            QLocalServer.removeServer(CONTROL_SOCKET)  # stale socket from a crash
            if self.server.listen(CONTROL_SOCKET):
                self.server.newConnection.connect(self._on_connection)
            else:
                print("Could not open the control socket; the widget and "
                      "`keepawake` commands will not work.", file=sys.stderr)

        self.ticker = QTimer()
        self.ticker.setInterval(1000)
        self.ticker.timeout.connect(self._tick)
        self.ticker.start()  # also lets Python handle SIGINT/SIGTERM promptly

        self._apply_mode(place=(self.mode == "widget"))
        self._refresh()

    # ----- UI -----
    def _build_menu(self) -> None:
        self.status_action = QAction("Not keeping awake")
        self.status_action.setEnabled(False)
        self.menu.addAction(self.status_action)
        self.menu.addSeparator()
        for i, (label, secs) in enumerate(DURATIONS):
            act = self.menu.addAction(label)
            act.triggered.connect(lambda _=False, s=secs, i=i: self.start(s, step=i))
        custom = self.menu.addAction("Custom…")
        custom.triggered.connect(self._custom)
        self.menu.addSeparator()
        self.off_action = self.menu.addAction("Turn off")
        self.off_action.triggered.connect(self.stop)
        self.menu.addSeparator()
        mode_menu = self.menu.addMenu("Show as")
        self._mode_group = QActionGroup(self.menu)
        for key, label in MODES.items():
            act = mode_menu.addAction(label)
            act.setCheckable(True)
            act.setActionGroup(self._mode_group)
            act.setChecked(key == self.mode)
            act.triggered.connect(lambda _=False, k=key: self.set_mode(k))
            self.mode_actions[key] = act
        quit_action = self.menu.addAction("Quit")
        quit_action.triggered.connect(self.quit)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # Left click cycles: off -> 15 min -> 30 min -> ... -> Indefinitely -> off.
        # Middle click turns it off. Right click opens the menu (handled by Qt).
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._cycle()
        elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self.stop()

    def _cycle(self) -> None:
        nxt = 0 if self.step is None else self.step + 1
        if nxt >= len(DURATIONS):
            self.stop()
        else:
            self.start(DURATIONS[nxt][1], step=nxt)

    def _custom(self) -> None:
        minutes, ok = QInputDialog.getInt(
            None, APP_NAME, "Keep awake for how many minutes?", 90, 1, MAX_CUSTOM_MINUTES
        )
        if ok:
            self.start(minutes * 60)

    def _refresh(self) -> None:
        active = self.inhibitor.active
        self.off_action.setEnabled(active)
        if not active:
            label = ""
            text = "Not keeping awake"
        elif self.deadline is None:
            label = "∞"  # infinity sign
            text = "Keeping awake: until turned off"
        else:
            left = int(self.deadline - time.monotonic())
            label = short_label(left)
            text = f"Keeping awake: {fmt_remaining(left)} left"
        if label != self._shown_label:  # only redraw when the text changes
            self._shown_label = label
            self.tray.setIcon(make_icon(active, label))
        self.status_action.setText(text)
        self.tray.setToolTip(f"{APP_NAME}\n{text}")
        self._write_state()

    # ----- display mode -----
    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            return
        self.mode = mode
        self.settings.setValue("mode", mode)
        self.settings.sync()
        self.mode_actions[mode].setChecked(True)
        self._apply_mode(place=True)

    def _apply_mode(self, place: bool) -> None:
        """Show the interface for the chosen mode, and only that one.

        widget: put the widget on the panel (if it is not there) and hide the tray icon.
        tray:   show the tray icon and take the widget off the panel.
        `place` is False at startup in tray mode, so a widget you added by hand is not
        removed behind your back. If the widget cannot be placed (no Plasma panel to
        script), the tray icon stays visible so there is always a way to control the app."""
        if self.mode == "widget":
            if place and not run_plasma_script(_JS_ENSURE_WIDGET):
                print("Could not put the widget on the panel; keeping the tray icon.",
                      file=sys.stderr)
                self.tray.show()
                return
            self.tray.hide()
        else:
            if place:
                run_plasma_script(_JS_REMOVE_WIDGET)
            self.tray.show()

    # ----- control socket and state file (used by the panel widget) -----
    def status_line(self) -> str:
        if not self.inhibitor.active:
            return "off"
        if self.deadline is None:
            return "on inf"
        return f"on {max(0, int(self.deadline - time.monotonic()))}"

    def handle_command(self, line: str) -> str:
        parts = line.split()
        if not parts:
            return "error: empty command"
        cmd, args = parts[0], parts[1:]
        if cmd == "start":
            ok, secs = parse_start(args[0] if args else "")
            if not ok:
                return "error: usage: start MINUTES|inf"
            self.start(secs)
            return self.status_line()
        if cmd == "stop":
            self.stop()
            return "off"
        if cmd == "status":
            return self.status_line()
        if cmd == "mode":
            if args and args[0] in MODES:
                self.set_mode(args[0])
                return f"mode {self.mode}"
            return "error: usage: mode tray|widget"
        return "error: unknown command"

    def _on_connection(self) -> None:
        assert self.server is not None
        while True:
            conn = self.server.nextPendingConnection()
            if conn is None:
                return
            conn.readyRead.connect(lambda c=conn: self._on_command(c))
            conn.disconnected.connect(conn.deleteLater)

    def _on_command(self, conn) -> None:
        if not conn.canReadLine():
            return
        line = bytes(conn.readLine()).decode("utf-8", "replace").strip()
        conn.write((self.handle_command(line) + "\n").encode())
        conn.disconnectFromServer()  # flushes the reply first

    def _write_state(self) -> None:
        """Write "off|on inf|on DEADLINE_EPOCH TIMESTAMP" for the panel widget. The
        timestamp is a heartbeat: the widget treats an old file as "app not running"."""
        if not STATE_FILE:
            return
        now = time.time()
        if not self.inhibitor.active:
            body = "off"
        elif self.deadline is None:
            body = "on inf"
        else:
            body = f"on {now + (self.deadline - time.monotonic()):.1f}"
        tmp = STATE_FILE + ".tmp"
        try:
            with open(tmp, "w") as f:
                f.write(f"{body} {now:.1f}\n")
            os.replace(tmp, STATE_FILE)
        except OSError:
            pass

    # ----- behaviour -----
    def start(self, seconds: int | None, step: int | None = None) -> None:
        """Start (or restart) keeping awake. `step` is the DURATIONS index, if any."""
        self.step = step
        if not self.inhibitor.acquire():
            self.step = None
            self.tray.showMessage(
                APP_NAME,
                "The desktop did not accept the request, so nothing is being blocked.",
                QSystemTrayIcon.MessageIcon.Warning,
            )
            self.deadline = None
            self._refresh()
            return
        self.deadline = None if seconds is None else time.monotonic() + seconds
        self._refresh()

    def stop(self, notify: bool = False) -> None:
        self.inhibitor.release()
        self.deadline = None
        self.step = None
        self._refresh()
        if notify:
            self.tray.showMessage(
                APP_NAME,
                "Time is up. Normal sleep and screen settings are back.",
                QSystemTrayIcon.MessageIcon.Information,
            )

    def _tick(self) -> None:
        if self.inhibitor.active and self.deadline is not None:
            if time.monotonic() >= self.deadline:
                self.stop(notify=True)
                return
        self._refresh()

    def quit(self) -> None:
        self.inhibitor.release()
        if self.server:
            self.server.close()
        if STATE_FILE:
            try:
                os.remove(STATE_FILE)
            except OSError:
                pass
        self.tray.hide()
        self.app.quit()


def main() -> int:
    args = sys.argv[1:]
    settings = QSettings(APP_NAME, APP_NAME)

    # `keepawake mode X` with no running app: just save the choice.
    if args and args[0] == "mode":
        if len(args) > 1 and args[1] in MODES:
            settings.setValue("mode", args[1])
            settings.sync()
            print(f"mode {args[1]}")
            return 0
        print("error: usage: mode tray|widget", file=sys.stderr)
        return 1

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)  # tray app: no main window

    if load_mode(settings) == "tray" and not QSystemTrayIcon.isSystemTrayAvailable():
        print("No system tray available.", file=sys.stderr)
        return 1

    # Only one copy at a time.
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    lock = QLockFile(os.path.join(runtime, "keepawake.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        print("KeepAwake is already running.", file=sys.stderr)
        return 0

    tray = TrayApp(app, settings)

    # Optional: `keepawake 90` or `keepawake start 90` starts straight away.
    if args:
        start_arg = (args[1] if len(args) > 1 else "") if args[0] == "start" else args[0]
        ok, secs = parse_start(start_arg)
        if ok:
            tray.start(secs)

    signal.signal(signal.SIGINT, lambda *_: tray.quit())
    signal.signal(signal.SIGTERM, lambda *_: tray.quit())

    code = app.exec()
    lock.unlock()
    return code


if __name__ == "__main__":
    sys.exit(main())
