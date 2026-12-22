"""Start one app outside Tor while everything else stays in it.

The app runs in its own systemd user slice; core.split recognises that cgroup
and the Tor firewall lets its connections go straight out.  Runs as the user.

Names the app looks up through the system resolver still go through Tor's DNS;
only its connections are direct.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from core.split import DIRECT_SLICE
from core.torify.launcher import _CHROMIUM, _FIREFOX, LaunchError, parse_desktop

_PROXY_VARS = {"all_proxy", "http_proxy", "https_proxy", "socks_proxy", "ftp_proxy"}


def prepare(argv: list[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """argv and environment that keep the app off the system's Tor proxy and
    inside our cgroup."""
    exe = Path(argv[0]).name
    names = {Path(a).name for a in argv[:6]}
    if "flatpak" in names or "snap" in names or argv[0].startswith("/snap/"):
        # They move the app into a cgroup of their own; it would stay in Tor.
        raise LaunchError("Flatpak and Snap apps cannot run outside Tor")
    env = {k: v for k, v in env.items() if k.lower() not in _PROXY_VARS}
    # Chromium and Electron apps leave the cgroup they are started in unless
    # they believe a sandbox put them there.
    env["FLATPAK_SANDBOX_DIR"] = "/"
    if exe in _CHROMIUM:
        argv = [argv[0], "--no-proxy-server", *argv[1:]]
    elif exe in _FIREFOX:
        env["GSETTINGS_BACKEND"] = "memory"      # where it reads the system proxy
    return argv, env


def launch(path: str, reload_rules: Callable[[], object]) -> str:
    """Start the app of a .desktop file outside Tor; returns its name."""
    name, argv = parse_desktop(path)
    argv, env = prepare(argv, dict(os.environ))
    if not shutil.which(argv[0]):
        raise LaunchError(f"{argv[0]} is not installed")
    r = subprocess.run(["systemctl", "--user", "start", DIRECT_SLICE],
                       capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        raise LaunchError(r.stderr.strip() or "the systemd user session is not available")
    # The rule can only name a cgroup that exists, so: slice, rule, app.
    reload_rules()
    subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet", "--collect",
                      f"--slice={DIRECT_SLICE}", "--", *argv], env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return name
