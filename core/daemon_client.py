#!/usr/bin/env python3
"""
Entropy Shield — Daemon Client
==============================

Thin client used by the GUI (running as the unprivileged desktop user) to talk
to the root :mod:`core.daemon` over its Unix-domain socket.

The GUI's worker threads were written against a ``subprocess.Popen`` whose
``stdin``/``stdout`` pipes carried the line protocol.  To keep that code
unchanged, :class:`DaemonClient` exposes the same small surface:

    client.stdin.write(b"connect ...\\n");  client.stdin.flush()
    line = client.stdout.readline()
    client.poll()        # None while connected, exit-ish code once closed
    client.wait(timeout) # no-op for a socket, kept for API symmetry
    client.close()       # tear down the connection (replaces proc.kill())

A connection corresponds to one privileged session: the daemon rolls back any
state when the socket closes, so closing the client is a safe disconnect.
"""
from __future__ import annotations
import socket
import threading

# Must match core/daemon.py
SOCKET_PATH = "/run/entropy-shield/daemon.sock"


class DaemonError(RuntimeError):
    """Raised when the daemon socket cannot be reached."""


class DaemonClient:
    """Popen-compatible wrapper around the daemon's Unix socket connection."""

    def __init__(self, sock: socket.socket):
        self._sock = sock
        self.stdin  = sock.makefile("wb")
        self.stdout = sock.makefile("rb")
        self._closed = False
        # One request/response exchange at a time.  The GUI talks to the
        # daemon from several worker threads (circuit info, new circuit,
        # disconnect, panic); without this two of them could interleave
        # their reads and each consume the other's reply.
        self.lock = threading.Lock()

    # ── construction ──────────────────────────────────────────────────────────
    @classmethod
    def connect(cls, path: str = SOCKET_PATH, timeout: float = 10.0) -> "DaemonClient":
        """Open a connection to the daemon, raising :class:`DaemonError` on failure."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(path)
        except FileNotFoundError:
            sock.close()
            raise DaemonError(
                "Entropy Shield daemon is not running. "
                "Start it with:  sudo systemctl start entropy-shield"
            )
        except PermissionError:
            sock.close()
            raise DaemonError(
                "Permission denied connecting to the Entropy Shield daemon. "
                "Your user must be in the 'entropy-shield' group "
                "(log out and back in after installing)."
            )
        except OSError as exc:
            sock.close()
            raise DaemonError(f"Cannot reach Entropy Shield daemon: {exc}")
        # Blocking I/O for the rest of the session (the GUI runs this on a thread).
        sock.settimeout(None)
        return cls(sock)

    # ── Popen-compatible API ──────────────────────────────────────────────────
    def poll(self):
        """Return None while the connection is open, 0 once it has been closed.

        "Closed" includes the daemon side going away (crash, restart): a
        zero-byte non-consuming peek means the peer sent EOF.  Previously only
        our own close() counted, so a dead daemon looked alive forever and the
        GUI's kill-switch path for it could never trigger.
        """
        if self._closed:
            return 0
        try:
            if self._sock.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b"":
                return 0
        except (BlockingIOError, InterruptedError):
            pass          # open, nothing pending
        except OSError:
            return 0      # reset / bad fd
        return None

    def wait(self, timeout=None):  # noqa: ARG002 - signature parity with Popen
        """No child process to reap; present only for API symmetry."""
        return 0 if self._closed else None

    def kill(self) -> None:
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for f in (self.stdin, self.stdout):
            try:
                f.close()
            except Exception:
                pass
        try:
            self._sock.close()
        except Exception:
            pass


def split_request(command: str, session: "DaemonClient | None" = None,
                  timeout: float = 20.0) -> dict:
    """Send split_reload / split_status and return the daemon's state.

    The daemon serves one connection at a time, so while a session is open the
    request has to go through it; otherwise a short connection is made.
    """
    import json
    own = session is None or session.poll() is not None
    client = DaemonClient.connect() if own else session
    try:
        if not client.lock.acquire(timeout=timeout):
            raise DaemonError("Entropy Shield is busy; try again in a moment.")
        try:
            if own:
                client._sock.settimeout(timeout)
            client.stdin.write(command.encode() + b"\n")
            client.stdin.flush()
            for _ in range(500):
                raw = client.stdout.readline()
                if not raw:
                    break
                line = raw.decode(errors="replace").strip()
                if line.startswith("[SPLIT] {"):
                    return json.loads(line[8:])
                if line == "[ERR] unknown command":
                    raise DaemonError("The Entropy Shield service is an older version; "
                                      "restart it.")
            raise DaemonError("The Entropy Shield service did not answer.")
        finally:
            client.lock.release()
    except (OSError, ValueError) as exc:
        raise DaemonError(f"No answer from the Entropy Shield service: {exc}")
    finally:
        if own:
            client.close()


def daemon_available(path: str = SOCKET_PATH) -> bool:
    """Best-effort check: can we currently open a session to the daemon?"""
    try:
        client = DaemonClient.connect(path, timeout=2.0)
    except DaemonError:
        return False
    client.close()
    return True
