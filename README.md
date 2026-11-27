# KeepAwake

A tiny app that keeps your PC awake for as long as you choose. Pick a duration
(15 min, 30 min, 1 h, 2 h, 4 h, 8 h, Indefinitely, or Custom) and screen
blanking, screen locking and automatic sleep are blocked until the time runs out
or you turn it off.

It shows up either as a **tray icon** or as a **Plasma panel widget** (a cup that
stretches into a pill with the countdown while it is on).

| Off | On (countdown) | Right-click menu |
|---|---|---|
| ![Widget off: a grey cup in a circle](docs/screenshots/widget-off.png) | ![Widget on: an amber pill showing the cup and 14:57 left](docs/screenshots/widget-on.png) | ![Widget menu: durations, Turn off, Show in tray instead](docs/screenshots/widget-menu.png) |

Built for KDE Plasma 6 on Wayland as a minimal replacement for caffeine-ng.
The tray mode also works on other desktops that honour the standard
`org.freedesktop.ScreenSaver` / `PowerManagement` D-Bus APIs or systemd-logind.

## Install

Requires PyQt6 (Arch: `pacman -S python-pyqt6`).

```
install -Dm755 keepawake.py ~/.local/bin/keepawake
install -Dm644 keepawake.desktop ~/.local/share/applications/keepawake.desktop
install -Dm644 keepawake.desktop ~/.config/autostart/keepawake.desktop   # optional: start at login
```

`~/.local/bin` must be on your `PATH` (the panel widget runs `keepawake`
by name), or put the full path in the `Exec=` line of the .desktop files.

### Optional: the panel widget (KDE Plasma 6)

```
kpackagetool6 --type Plasma/Applet --install plasmoid/org.keepawake.widget
# later, to update:  kpackagetool6 --type Plasma/Applet --upgrade plasmoid/org.keepawake.widget
```

Then choose **Show as > Panel widget** in the tray icon's right-click menu (or
run `keepawake mode widget`). The app puts the widget on your panel and hides
the tray icon. Switching back to **Tray icon** removes the widget again. Only
one of the two is shown at a time. If the widget can't be placed, the tray icon
stays visible so you can always reach the app.

## Use

Tray icon and panel widget behave the same:

- **Left-click** cycles: off, 15 min, 30 min, 1 h, 2 h, 4 h, 8 h, Indefinitely,
  then back to off. Each click restarts the countdown at the new step.
- **Middle-click** turns it off. **Right-click** opens the menu: on the tray icon
  you can pick a duration directly, Custom…, Show as, Turn off or Quit; on the
  widget you can pick a duration, Turn off, or **Show in tray instead** to switch
  back to the tray icon.
- The tray icon shows the time left (minutes under an hour, e.g. `45`, otherwise
  hours, e.g. `2h`); hover for the exact countdown. The widget shows it in full.

### Command line

These talk to the running app:

```
keepawake                    start the app
keepawake start MINUTES|inf  start (or restart) keeping awake
keepawake 90                 same as `keepawake start 90`
keepawake stop               stop keeping awake
keepawake status             prints "off", "on inf" or "on SECONDS_LEFT"
keepawake mode tray|widget   choose how it is shown
```

## How it works / security

- Takes three "stay awake" locks: KDE/fdo PowerManagement, fdo ScreenSaver
  (session bus) and a systemd-logind `idle:sleep` block lock.
- All locks are tied to the process, so a crash or kill releases them.
- No network access and no subprocesses (the panel widget is a separate front
  end that runs `keepawake ...` commands). Files used, all small and local:

  | File | Purpose |
  |---|---|
  | `$XDG_RUNTIME_DIR/keepawake.lock` | stops a second copy from starting |
  | `$XDG_RUNTIME_DIR/keepawake.sock` | control socket for the commands (user only) |
  | `$XDG_RUNTIME_DIR/keepawake.state` | current state, refreshed every second, read by the widget |
  | `~/.config/KeepAwake/` | the chosen "Show as" mode |

- Single dependency: PyQt6. One Python file plus a small QML widget, easy to audit.

## Known limits

- Whether KDE's PowerDevil acts on its two locks could not be confirmed from
  its status properties (even KDE's own `kde-inhibit` shows nothing there);
  the logind lock is verifiable with `systemd-inhibit --list`.
- KDE Plasma 6.8 may ask you to approve the systemd-logind sleep lock ("KeepAwake
  wants to block sleep"). The app takes its locks once per activation and keeps
  them while you change the duration, so you should see at most one prompt.
  If stale prompts ever pile up, `systemctl --user restart plasma-powerdevil.service`
  clears them.
- Placing and removing the panel widget uses Plasma's D-Bus scripting API, so
  widget mode is Plasma-only.
- Manual timer only: no auto-detection of fullscreen video or media.

## License

MIT, see [LICENSE](LICENSE).
