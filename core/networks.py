"""Which network is the machine on, and does the user trust it?

NetworkManager's own profiles identify a network: a Wi-Fi profile is made the
first time the user joins it, a wired one per port.  A profile's UUID is
stable across renames, so the trusted list stores UUIDs with a name to show.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass

# Connection types that are a real way out of the machine.  VPNs, tunnels,
# bridges and loopback are not "networks the user joined".
PHYSICAL = {
    "802-11-wireless": "wifi",
    "802-3-ethernet": "wired",
    "gsm": "mobile",
    "cdma": "mobile",
    "bluetooth": "mobile",
    "pppoe": "wired",
}

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@dataclass(frozen=True)
class Network:
    uuid: str
    name: str
    kind: str          # wifi | wired | mobile


def valid_uuid(v: object) -> bool:
    return isinstance(v, str) and bool(_UUID.match(v))


def split_terse(line: str) -> list[str]:
    """Split an ``nmcli -t`` line: fields are ':'-separated, '\\:' is a colon."""
    out, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def parse_active(raw: str) -> list[Network]:
    """``nmcli -t -f NAME,UUID,TYPE connection show --active`` → physical ones."""
    nets = []
    for line in raw.splitlines():
        parts = split_terse(line)
        if len(parts) < 3:
            continue
        name, uuid, ctype = parts[0], parts[1], parts[2]
        kind = PHYSICAL.get(ctype)
        if kind and valid_uuid(uuid):
            name = "".join(ch for ch in name if ch.isprintable())[:64]
            nets.append(Network(uuid, name, kind))
    return nets


def available() -> bool:
    return shutil.which("nmcli") is not None


ACTIVE_CMD = ["nmcli", "-t", "-f", "NAME,UUID,TYPE", "connection", "show", "--active"]
MONITOR_CMD = ["nmcli", "monitor"]


def active() -> list[Network]:
    if not available():
        return []
    try:
        r = subprocess.run(ACTIVE_CMD, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return parse_active(r.stdout) if r.returncode == 0 else []


def verdict(nets: list[Network], trusted: list[dict]) -> str:
    """'none' (offline), 'trusted' (every network in use is trusted) or
    'untrusted' (at least one is not)."""
    if not nets:
        return "none"
    ok = {t.get("uuid") for t in trusted if isinstance(t, dict)}
    return "trusted" if all(n.uuid in ok for n in nets) else "untrusted"
