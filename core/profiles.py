"""One-click profiles: a mode plus the settings that go with it.

A profile only sets what it names.  The Mullvad location the user picked is
left alone, and so is everything not listed here.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Profile:
    key: str
    mode: str                                   # "entropy" | "mullvad"
    title: str                                  # English; translated by the GUI
    summary: str
    layers: dict = field(default_factory=dict)  # Entropy layers to turn on
    mullvad: dict = field(default_factory=dict) # Mullvad flags (core.mullvad.set_flag)


PROFILES: tuple[Profile, ...] = (
    Profile(
        "everyday", "mullvad", "Everyday",
        "Mullvad VPN, single hop, for speed. Lockdown off.",
        mullvad={"multihop": False, "daita": False, "quantum": True, "lockdown": False},
    ),
    Profile(
        "private", "entropy", "Private",
        "Tor and DNSCrypt: every connection leaves through Tor.",
        layers={"use_tor": True, "use_dnscrypt": True, "use_i2p": False,
                "use_onion_server": False},
    ),
    Profile(
        "maximum", "mullvad", "Maximum",
        "Mullvad with multihop, DAITA, quantum-resistant tunnel and lockdown.",
        mullvad={"multihop": True, "daita": True, "quantum": True, "lockdown": True},
    ),
)

BY_KEY = {p.key: p for p in PROFILES}


def get(key: str) -> Profile | None:
    return BY_KEY.get(key)


def matching(mode: str, layers: dict, flags: dict) -> str:
    """The profile the current setup equals, or "" (for a check mark)."""
    for p in PROFILES:
        if p.mode != mode:
            continue
        if p.mode == "entropy":
            if all(bool(layers.get(k)) == v for k, v in p.layers.items()):
                return p.key
        elif all(flags.get(k) is v for k, v in p.mullvad.items()):
            return p.key
    return ""
