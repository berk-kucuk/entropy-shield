"""Talk to the running Entropy Shield from outside: the KDE panel widget and
``entropy-shield --toggle`` style commands.

* State: the window writes a small JSON file in the user's runtime directory
  (``$XDG_RUNTIME_DIR/entropy-shield/state.json``, a 0700 directory only the
  user can read).  The panel widget reads it.
* Commands: a local socket next to it accepts one short line per connection.
  Only a fixed set of commands is understood; anything else is ignored.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

COMMANDS = ("toggle", "connect", "disconnect", "reconnect", "show", "hide")
_PROFILE = re.compile(r"^profile:[a-z]{1,16}$")
_LOCATION = re.compile(r"^location:[a-z0-9 -]{1,40}$")


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(base) / "entropy-shield"


def state_path() -> Path:
    return runtime_dir() / "state.json"


def socket_path() -> Path:
    return runtime_dir() / "control.sock"


def _ensure_dir() -> Path | None:
    d = runtime_dir()
    try:
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = d.lstat()
        if st.st_uid != os.getuid() or not os.path.isdir(d) or os.path.islink(d):
            return None
        os.chmod(d, 0o700)
        return d
    except OSError:
        return None


def valid_command(line: str) -> bool:
    return line in COMMANDS or bool(_PROFILE.match(line)) or bool(_LOCATION.match(line))


def write_state(state: str, mode: str, where: str = "", since: float | None = None,
                profile: str = "", strings: dict | None = None, ip: str = "",
                down: float = 0.0, up: float = 0.0,
                locations: list[dict] | None = None) -> None:
    d = _ensure_dir()
    if d is None:
        return
    data = {
        "pid": os.getpid(),
        "state": state,            # connected | connecting | blocked | disconnected
        "mode": mode,
        "where": where[:120],
        "since": int(since) if since else 0,
        "profile": profile,
        "ip": ip[:45],
        # Bytes per second, for the panel widget's traffic line.
        "down": max(0, int(down)),
        "up": max(0, int(up)),
        "updated": int(time.time()),
        # Mullvad locations to switch to: {key, name, ms, current}.
        "locations": locations or [],
        # The panel widget shows these, so it speaks the window's language.
        "strings": {str(k)[:32]: str(v)[:80] for k, v in (strings or {}).items()},
    }
    tmp = d / "state.json.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, d / "state.json")
    except OSError:
        pass


def clear_state() -> None:
    for p in (state_path(), socket_path()):
        try:
            p.unlink()
        except OSError:
            pass


def read_state() -> dict:
    try:
        d = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    pid = d.get("pid")
    try:
        if not isinstance(pid, int) or pid <= 0:
            return {}
        os.kill(pid, 0)
    except OSError:
        return {}
    return d


def send(command: str, timeout_ms: int = 1500) -> bool:
    """Send one command to the running window.  False: none is running."""
    if not valid_command(command):
        return False
    from PyQt6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(str(socket_path()))
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write((command + "\n").encode())
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    return True


class Server:
    """The window's end: calls on_command(line) for each valid command."""

    def __init__(self, on_command, parent=None):
        from PyQt6.QtNetwork import QLocalServer
        self._on_command = on_command
        self._server = QLocalServer(parent)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._accept)
        self.listening = False
        if _ensure_dir() is None:
            return
        path = str(socket_path())
        QLocalServer.removeServer(path)
        self.listening = self._server.listen(path)

    def _accept(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            buf = bytearray()

            def read(s=sock, b=buf) -> None:
                b.extend(s.readAll().data()[:256])
                if b"\n" in b or len(b) >= 128:
                    line = bytes(b).split(b"\n", 1)[0].decode("ascii", "replace").strip()
                    s.disconnectFromServer()
                    if valid_command(line):
                        self._on_command(line)
            sock.readyRead.connect(read)
            sock.disconnected.connect(sock.deleteLater)

    def close(self) -> None:
        self._server.close()
