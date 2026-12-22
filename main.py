#!/usr/bin/env python3
from __future__ import annotations
import sys
import os

# Ensure NixOS system paths are always available
for _p in ("/run/current-system/sw/bin", "/run/wrappers/bin",
           "/nix/var/nix/profiles/default/bin"):
    if _p not in os.environ.get("PATH", ""):
        os.environ["PATH"] = _p + ":" + os.environ.get("PATH", "")

# Keep a module-level reference so the lock is held for the entire lifetime
# of the process.  Without this the file handle is GC'd and the lock drops.
_instance_lock = None


def _lock_dir() -> str:
    """Return a private, user-owned directory to hold the single-instance lock.

    Never /tmp: it is world-writable, so on a shared machine another account
    could hold "entropy-shield.lock" open to keep the app from ever starting,
    or point it at a symlink and have us truncate a file of theirs choosing.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isdir(runtime):
        return runtime
    fallback = os.path.join(os.path.expanduser("~"), ".cache", "entropy-shield")
    os.makedirs(fallback, mode=0o700, exist_ok=True)
    return fallback


def _acquire_lock() -> bool:
    """Return True if this is the first instance, False if one is already running."""
    global _instance_lock
    import fcntl
    lock_path = os.path.join(_lock_dir(), "entropy-shield.lock")
    try:
        fd = os.open(lock_path,
                     os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        _instance_lock = os.fdopen(fd, "w")
        fcntl.flock(_instance_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


_REMOTE_FLAGS = {"--toggle": "toggle", "--connect": "connect",
                 "--disconnect": "disconnect", "--reconnect": "reconnect",
                 "--show": "show"}


def _remote_command() -> str:
    """A command for the running window from the arguments, or ""."""
    for flag, cmd in _REMOTE_FLAGS.items():
        if flag in sys.argv:
            return cmd
    if "--location" in sys.argv:        # a Mullvad location: "se", "se sto", a server
        i = sys.argv.index("--location")
        if i + 1 < len(sys.argv):
            return "location:" + sys.argv[i + 1].strip().lower()
    if "--profile" in sys.argv:
        i = sys.argv.index("--profile")
        if i + 1 < len(sys.argv):
            return "profile:" + sys.argv[i + 1].strip().lower()
    return ""


def main() -> None:
    if "--status" in sys.argv:
        # For scripts and the panel widget: the window's state as JSON.
        import json
        from core import remote
        print(json.dumps(remote.read_state() or {"state": "not-running"}))
        sys.exit(0)

    command = _remote_command()
    if not _acquire_lock():
        if command or "--service" not in sys.argv:
            from core import remote
            if remote.send(command or "show"):
                sys.exit(0)
        print("Entropy Shield is already running.")
        sys.exit(0)
    if command == "disconnect":
        sys.exit(0)             # nothing is running, nothing to disconnect

    # Headless / systemd service mode: run the privileged daemon directly.
    # This must be invoked as root (systemd does this); it no longer shells out
    # to sudo/pkexec.  The desktop GUI talks to this daemon over its socket.
    if "--service" in sys.argv or "--headless" in sys.argv:
        if os.geteuid() != 0:
            print("ERROR: headless/service mode must run as root.\n"
                  "Use the systemd service instead:\n"
                  "    sudo systemctl enable --now entropy-shield")
            sys.exit(1)
        from core.daemon import main as daemon_main
        daemon_main()
        return

    # Only force QT_QPA_PLATFORM when neither Wayland nor X11 is set in env.
    if not os.environ.get("QT_QPA_PLATFORM"):
        if os.environ.get("WAYLAND_DISPLAY"):
            os.environ["QT_QPA_PLATFORM"] = "wayland"
        elif os.environ.get("DISPLAY"):
            os.environ["QT_QPA_PLATFORM"] = "xcb"

    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import Qt, QTimer
    # The language is fixed before any window module is imported: some of them
    # build their label tables at import time.
    from core.config import cfg
    from gui import i18n
    lang = i18n.set_language(i18n.resolve(cfg().get("language")))
    from gui.main_window import MainWindow

    # Start hidden in the system tray only (no visible window). Used by the
    # autostart entry so the app comes up in the tray on login without popping
    # the GUI open. The user can restore the window from the tray menu.
    start_hidden = "--tray" in sys.argv or "--minimized" in sys.argv

    app = QApplication(sys.argv)
    # Fusion draws the same on every desktop.  Platform styles (KDE Breeze in
    # particular) paint their own blue focus frame around buttons that ignores
    # the stylesheet and does not follow the button's shape.
    app.setStyle("Fusion")
    app.setApplicationName("Entropy Shield")
    # Tie the windows to entropy-shield.desktop: on Wayland this is the app_id
    # the dock matches against its pinned launcher (and KDE uses it on X11 too).
    # Without it the open window showed up as a second, separate dock icon.
    app.setDesktopFileName("entropy-shield")
    if i18n.is_rtl(lang):
        app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    # Keep running in the tray even when the main window is hidden/closed.
    app.setQuitOnLastWindowClosed(False)

    w = MainWindow()
    # --connect / --toggle with nothing running: start in the tray and connect;
    # --profile: open and apply it.  Give the window a moment to read the state.
    if not start_hidden and command not in ("connect", "toggle", "reconnect"):
        w.show()
    if command in ("connect", "toggle", "reconnect"):
        QTimer.singleShot(1500, lambda: w.run_remote_command("connect"))
    elif command.startswith(("profile:", "location:")):
        QTimer.singleShot(1500, lambda: w.run_remote_command(command))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
