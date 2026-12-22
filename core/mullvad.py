"""Mullvad VPN backend: drives the official ``mullvad`` CLI.

Entropy Shield does not ship or reimplement any part of Mullvad.  The user
installs Mullvad VPN (``mullvad-vpn`` / ``mullvad-vpn-bin``); its own root
daemon, ``mullvad-daemon``, owns the WireGuard tunnel, the firewall and DNS.
This module only runs the ``mullvad`` command-line client, which talks to that
daemon over its socket and needs no root.

Mullvad mode and the Entropy layers (Tor, DNSCrypt, I2P, Onion) never run at
the same time: both install system firewall and DNS rules, and the two sets
would fight.  :func:`is_active` is what both sides check before starting.

Every argument passed to the CLI is validated here, and the account number goes
to ``mullvad account login`` on stdin, never on the command line, where every
local user could read it from /proc.
"""
from __future__ import annotations

import ipaddress
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field

CLI = "mullvad"
_TIMEOUT = 15

_CODE = re.compile(r"^[a-z]{2,4}$")
_HOST = re.compile(r"^[a-z]{2}-[a-z]{3}-[a-z0-9]+-\d{3}$")
_ACCOUNT = re.compile(r"^\d{16}$")


class MullvadError(RuntimeError):
    """A Mullvad command failed; the message is safe to show the user."""


@dataclass
class Status:
    state: str = "unavailable"       # connected|connecting|disconnected|disconnecting|error|unavailable
    locked_down: bool = False        # Mullvad is blocking traffic (lockdown / kill switch)
    country: str = ""
    city: str = ""
    ip: str = ""
    hostname: str = ""
    error: str = ""
    latitude: float | None = None    # the exit's city, from Mullvad
    longitude: float | None = None
    entry_hostname: str = ""         # multihop entry relay

    @property
    def tunnel_up(self) -> bool:
        return self.state in ("connected", "connecting", "disconnecting")


@dataclass
class Account:
    logged_in: bool = False
    number: str = ""
    expiry: str = ""
    device: str = ""


@dataclass
class Relay:
    hostname: str
    provider: str = ""
    owned: bool = False
    ipv4: str = ""


@dataclass
class City:
    name: str
    code: str
    relays: list[Relay] = field(default_factory=list)


@dataclass
class Country:
    name: str
    code: str
    cities: list[City] = field(default_factory=list)


@dataclass
class CustomList:
    name: str
    locations: list[str] = field(default_factory=list)     # "se", "se got", "se-got-wg-001"


# Where Mullvad keeps its settings.  The file is world-readable; reading it is
# the only way to see every setting at once (``export-settings`` prints only
# what differs from the defaults).  Its layout is Mullvad's own and versioned,
# so every value is read with a fallback.
SETTINGS_FILE = "/etc/mullvad-vpn/settings.json"

DNS_BLOCKERS = ("ads", "trackers", "malware", "gambling", "adult_content", "social_media")
OBFUSCATION_MODES = ("auto", "off", "wireguard-port", "udp2tcp", "shadowsocks", "quic", "lwo")
IP_VERSIONS = ("any", "ipv4", "ipv6")
OWNERSHIP = ("any", "owned", "rented")


@dataclass
class Settings:
    """Every Mullvad setting the panel shows.  None: could not be read."""
    auto_connect: bool | None = None
    allow_lan: bool | None = None
    lockdown: bool | None = None
    ipv6: bool | None = None
    quantum: bool | None = None
    daita: bool | None = None
    daita_direct_only: bool | None = None
    multihop: bool | None = None
    entry: str = ""                       # multihop entry location, e.g. "se" / "se got"
    location: str = ""                    # exit location or custom list name
    custom_dns: bool | None = None
    dns_servers: list[str] = field(default_factory=list)
    blockers: dict[str, bool] = field(default_factory=dict)
    obfuscation: str = ""
    ip_version: str = ""
    mtu: int | None = None
    ownership: str = ""
    providers: list[str] = field(default_factory=list)   # [] = any
    beta: bool | None = None
    custom_lists: list[CustomList] = field(default_factory=list)


def available() -> bool:
    """Is the Mullvad CLI installed?"""
    return shutil.which(CLI) is not None


def _run(*args: str, stdin: str | None = None, timeout: int = _TIMEOUT) -> str:
    if not available():
        raise MullvadError("Mullvad VPN is not installed.")
    try:
        r = subprocess.run([CLI, *args], input=stdin, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise MullvadError(f"mullvad {args[0]} timed out.")
    except OSError as exc:
        raise MullvadError(f"Cannot run mullvad: {exc}")
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise MullvadError(msg[-1] if msg else f"mullvad {args[0]} failed.")
    return r.stdout


# ── state ─────────────────────────────────────────────────────────────────────

def parse_status(raw: str) -> Status:
    """Parse ``mullvad status --json``."""
    try:
        d = json.loads(raw)
    except ValueError:
        return Status(state="error", error="Unreadable status from Mullvad.")
    if not isinstance(d, dict):
        return Status(state="error", error="Unreadable status from Mullvad.")
    det = d.get("details") if isinstance(d.get("details"), dict) else {}
    loc = det.get("location") if isinstance(det.get("location"), dict) else {}
    state = str(d.get("state", "error"))
    st = Status(
        state=state,
        locked_down=bool(det.get("locked_down", False)),
        country=str(loc.get("country") or ""),
        city=str(loc.get("city") or ""),
        ip=str(loc.get("ipv4") or loc.get("ipv6") or ""),
        hostname=str(loc.get("hostname") or ""),
        entry_hostname=str(loc.get("entry_hostname") or ""),
    )
    try:
        lat, lon = float(loc["latitude"]), float(loc["longitude"])
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            st.latitude, st.longitude = lat, lon
    except (KeyError, TypeError, ValueError):
        pass
    if state == "error":
        cause = det.get("cause")
        if isinstance(cause, dict):       # {"reason": "is_offline", "details": …}
            cause = cause.get("reason") or json.dumps(cause)[:120]
        st.error = str(cause or "").replace("_", " ")
        # In the error state Mullvad blocks traffic unless it failed to.
        st.locked_down = not det.get("block_failure")
    return st


_STATES = ("connected", "connecting", "disconnecting", "disconnected", "error")


def parse_event(raw: str) -> Status | None:
    """One line of ``listen_command()``.  With --json the CLI also prints new
    relay lists, settings, devices and versions there, unlabelled; those say
    nothing about the tunnel, so they are None (one read as an error state
    once showed "traffic blocked" on a working tunnel)."""
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(d, dict) or d.get("state") not in _STATES:
        return None
    return parse_status(raw)


def status() -> Status:
    if not available():
        return Status()
    try:
        return parse_status(_run("status", "--json"))
    except MullvadError as exc:
        # Installed, but the daemon is not running.
        return Status(state="unavailable", error=str(exc))


def listen_command() -> list[str]:
    """``mullvad status --json listen``: the current state, then one JSON
    line per change, for as long as the daemon runs.  Read it with
    parse_event(): other events are printed there too."""
    return [CLI, "status", "--json", "listen"]


def is_active() -> bool:
    """True when Mullvad holds the network: a tunnel, or lockdown blocking."""
    st = status()
    return st.tunnel_up or st.locked_down or st.state == "error"


def parse_account(raw: str) -> Account:
    acc = Account()
    for line in raw.splitlines():
        key, _, val = line.partition(":")
        key, val = key.strip().lower(), val.strip()
        if key == "mullvad account" and val:
            acc.logged_in = True
            acc.number = re.sub(r"\D", "", val)
        elif key == "expires at":
            acc.expiry = val
        elif key == "device name":
            acc.device = val
    return acc


def account() -> Account:
    try:
        return parse_account(_run("account", "get"))
    except MullvadError:
        return Account()


def login(number: str) -> None:
    number = re.sub(r"\s+", "", number)
    if not _ACCOUNT.match(number):
        raise MullvadError("A Mullvad account number is 16 digits.")
    # Sent on stdin: an argument would be visible to every user in /proc.
    _run("account", "login", stdin=number + "\n", timeout=30)


def logout() -> None:
    _run("account", "logout", timeout=30)


def get_lockdown() -> bool:
    try:
        return _run("lockdown-mode", "get").strip().lower().endswith(": on")
    except MullvadError:
        return False


def current_location() -> str:
    """The 'Location:' constraint from ``mullvad relay get`` (e.g. 'country se')."""
    try:
        out = _run("relay", "get")
    except MullvadError:
        return ""
    for line in out.splitlines():
        key, _, val = line.partition(":")
        if key.strip() == "Location":
            return val.strip()
    return ""


_COUNTRY_LINE = re.compile(r"^(\S.*?) \(([a-z]{2,4})\)\s*$")
_CITY_LINE = re.compile(r"^\t(\S.*?) \(([a-z]{2,4})\) @")
_RELAY_LINE = re.compile(r"^\t\t([a-z0-9-]+) \(([0-9.]*)[^)]*\) - hosted by (.+?) \((Mullvad-owned|rented)\)")


def parse_relays(raw: str) -> list[Country]:
    """Parse ``mullvad relay list`` into countries, cities and servers."""
    out: list[Country] = []
    for line in raw.splitlines():
        m = _COUNTRY_LINE.match(line)
        if m:
            out.append(Country(m.group(1), m.group(2)))
            continue
        m = _CITY_LINE.match(line)
        if m and out:
            out[-1].cities.append(City(m.group(1), m.group(2)))
            continue
        m = _RELAY_LINE.match(line)
        if m and out and out[-1].cities:
            out[-1].cities[-1].relays.append(
                Relay(m.group(1), m.group(3), m.group(4) == "Mullvad-owned", m.group(2)))
    return out


def providers(countries: list[Country]) -> list[str]:
    return sorted({r.provider for c in countries for ci in c.cities for r in ci.relays},
                  key=str.lower)


def valid_location_key(key: object) -> bool:
    """A favourite: "se", "se got" or a relay hostname (never anything else
    reaches the CLI)."""
    if not isinstance(key, str):
        return False
    parts = key.split(" ")
    if len(parts) == 1:
        return bool(_CODE.match(parts[0]) or _HOST.match(parts[0]))
    return len(parts) == 2 and all(_CODE.match(p) for p in parts)


def location_parts(key: str) -> tuple[str, str, str]:
    """A location key → (country, city, hostname) for :func:`set_location`."""
    if _HOST.match(key):
        return "", "", key
    country, _sp, city = key.partition(" ")
    return country, city, ""


# ── latency ───────────────────────────────────────────────────────────────────

_PING_MS = re.compile(r"time[=<]([\d.]+) ?ms")


def ping(ip: str, timeout: float = 1.0) -> float | None:
    """Round trip to a relay in ms (one ICMP echo, no root), None if no answer.

    Measured beside the tunnel (``mullvad-exclude``): through it, every relay
    would also show the way to the present exit and back."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return None
    exe = shutil.which("ping")
    if not exe:
        return None
    cmd = [exe, "-n", "-q", "-c", "1", "-W", str(max(1, round(timeout))), str(addr)]
    beside = shutil.which("mullvad-exclude")
    for argv in ([[beside, *cmd]] if beside else []) + [cmd]:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout + 2)
        except (subprocess.TimeoutExpired, OSError):
            return None
        if r.stdout.strip():
            break           # ping ran; no output: mullvad-exclude itself failed
    if r.returncode != 0:
        return None
    m = re.search(r"= [\d.]+/([\d.]+)/", r.stdout) or _PING_MS.search(r.stdout)
    return float(m.group(1)) if m else None


def nearest_relays(countries: "list[Country]", home, count: int = 16) -> "list[Relay]":
    """One relay in each of the *count* cities closest to *home* (lon, lat);
    without a home, one per country."""
    from core import worldmap
    if home is None:
        return [c.cities[0].relays[0] for c in countries if c.cities and c.cities[0].relays]
    found = []
    for c in countries:
        for city in c.cities:
            at = worldmap.relay_place(city.relays[0].hostname) if city.relays else None
            if at is not None:
                found.append((worldmap.distance_km(home, at), city.relays[0].hostname,
                              city.relays[0]))
    found.sort(key=lambda f: f[:2])
    return [r for _d, _h, r in found[:count]] or nearest_relays(countries, None)


def ping_many(relays: "list[Relay]", workers: int = 16) -> dict[str, float]:
    """hostname → ms for the relays that answered."""
    from concurrent.futures import ThreadPoolExecutor
    todo = [r for r in relays if r.ipv4]
    out: dict[str, float] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(todo) or 1))) as pool:
        for r, ms in zip(todo, pool.map(lambda x: ping(x.ipv4), todo)):
            if ms is not None:
                out[r.hostname] = ms
    return out


# ── settings ──────────────────────────────────────────────────────────────────

def _dig(d, *keys, default=None):
    for k in keys:
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


def _on(v) -> bool | None:
    if isinstance(v, bool):
        return v
    if v in ("on", "off"):
        return v == "on"
    return None


def _location_text(loc, lists: dict[str, str]) -> str:
    """Mullvad's location constraint → "se", "se got", "se-got-wg-001" or a list name."""
    only = _dig(loc, "only")
    if not isinstance(only, dict):
        return ""
    if "custom_list" in only:
        return lists.get(_dig(only, "custom_list", "list_id", default=""), "")
    geo = only.get("location", only)
    if isinstance(geo, dict):
        if "hostname" in geo:
            h = geo["hostname"]
            return h[-1] if isinstance(h, list) and h else str(h)
        if "city" in geo:
            c = geo["city"]
            return " ".join(c) if isinstance(c, list) else str(c)
        if "country" in geo:
            return str(geo["country"])
    return ""


def parse_settings(d: dict) -> Settings:
    st = Settings()
    if not isinstance(d, dict):
        return st
    lists = {}
    for cl in _dig(d, "custom_lists", "custom_lists", default=[]) or []:
        if isinstance(cl, dict) and cl.get("name"):
            lists[cl.get("id", "")] = cl["name"]
            locs = []
            for loc in cl.get("locations") or []:
                if isinstance(loc, dict):
                    if loc.get("hostname"):
                        locs.append(loc["hostname"])
                    elif loc.get("city"):
                        locs.append(f"{loc.get('country', '')} {loc['city']}".strip())
                    elif loc.get("country"):
                        locs.append(loc["country"])
            st.custom_lists.append(CustomList(cl["name"], locs))
    rs = _dig(d, "relay_settings", "normal", default={})
    wg = _dig(d, "tunnel_options", "wireguard", default={})
    dns = _dig(d, "tunnel_options", "dns_options", default={})
    st.auto_connect = _on(d.get("auto_connect"))
    st.allow_lan = _on(d.get("allow_lan"))
    st.lockdown = _on(d.get("lockdown_mode", d.get("block_when_disconnected")))
    st.ipv6 = _on(_dig(d, "tunnel_options", "generic", "enable_ipv6"))
    st.quantum = _on(_dig(wg, "quantum_resistant"))
    st.daita = _on(_dig(wg, "daita", "enabled"))
    multi = _on(_dig(wg, "daita", "use_multihop_if_necessary"))
    st.daita_direct_only = None if multi is None else not multi
    st.multihop = _on(_dig(rs, "wireguard_constraints", "use_multihop"))
    st.entry = _location_text(_dig(rs, "wireguard_constraints", "entry_location"), lists)
    st.location = _location_text(_dig(rs, "location"), lists)
    st.custom_dns = None if dns.get("state") is None else dns.get("state") == "custom"
    st.dns_servers = [str(a) for a in _dig(dns, "custom_options", "addresses", default=[]) or []]
    st.blockers = {k: bool(_dig(dns, "default_options", f"block_{k}", default=False))
                   for k in DNS_BLOCKERS}
    obf = _dig(d, "obfuscation_settings", "selected_obfuscation", default="")
    st.obfuscation = str(obf).replace("_", "-") if obf else ""
    ipv = _dig(rs, "wireguard_constraints", "ip_version", default="")
    ipv = _dig(ipv, "only", default=ipv) if isinstance(ipv, dict) else ipv
    st.ip_version = {"v4": "ipv4", "v6": "ipv6"}.get(str(ipv).lower(), str(ipv).lower() or "any")
    mtu = _dig(wg, "mtu")
    st.mtu = mtu if isinstance(mtu, int) else None
    own = _dig(rs, "ownership", default="any")
    st.ownership = {"MullvadOwned": "owned", "Rented": "rented"}.get(
        _dig(own, "only", default=own) if isinstance(own, dict) else own,
        own if own in OWNERSHIP else "any")
    prov = _dig(rs, "providers", default="any")
    st.providers = list(_dig(prov, "only", "providers", default=[]) or []) \
        if isinstance(prov, dict) else []
    st.beta = _on(d.get("show_beta_releases"))
    return st


def settings() -> Settings:
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return parse_settings(json.load(f))
    except (OSError, ValueError):
        return Settings()


def relays() -> list[Country]:
    return parse_relays(_run("relay", "list", timeout=30))


# ── actions ───────────────────────────────────────────────────────────────────

def set_location(country: str, city: str = "", hostname: str = "") -> None:
    _run("relay", "set", "location", *_location_args(country, city, hostname))


def set_lockdown(on: bool) -> None:
    _run("lockdown-mode", "set", "on" if on else "off")


def connect() -> None:
    """Take over the network with Mullvad.  Call only with the Entropy layers off.

    Lockdown mode is the user's own Mullvad setting: connecting never changes
    it (an unread or stale value here once switched it off).
    """
    _run("connect")


def reconnect() -> None:
    """Pick another relay that matches the location (a new exit IP)."""
    _run("reconnect")


def disconnect() -> None:
    _run("disconnect")


def release() -> dict[str, bool]:
    """Give the network back: no tunnel, no lockdown, no auto-connect.

    Left on, lockdown keeps blocking all traffic once the tunnel is down, and
    Tor/DNSCrypt/I2P could never reach the internet.  Raises if Mullvad still
    holds the network afterwards, so the caller does not start the Entropy
    layers on top of it.

    Returns the lockdown and auto-connect values it turned off (only those it
    could read), so :func:`restore` can put them back in Mullvad mode.
    """
    if not available():
        return {}
    st = status()
    if st.state == "unavailable":
        return {}         # installed but the daemon is not running: nothing to release
    cur = settings()
    saved = {k: v for k, v in (("lockdown", cur.lockdown),
                               ("auto_connect", cur.auto_connect)) if v is not None}
    _run("disconnect")
    _run("lockdown-mode", "set", "off")
    _run("auto-connect", "set", "off")
    # The tunnel takes a moment to come down ("disconnecting").
    for _ in range(20):
        if not is_active():
            return saved
        time.sleep(0.25)
    raise MullvadError("Mullvad still holds the network. Disconnect it in Mullvad first.")


def restore(saved: dict) -> None:
    """Put back what :func:`release` turned off (back in Mullvad mode)."""
    for key in ("lockdown", "auto_connect"):
        if isinstance(saved.get(key), bool) and saved[key]:
            set_flag(key, True)


# ── settings: writing (always through the CLI) ────────────────────────────────

# name → the command that sets it; the value is appended as on/off.
_FLAGS = {
    "auto_connect":      ("auto-connect", "set"),
    "lockdown":          ("lockdown-mode", "set"),
    "ipv6":              ("tunnel", "set", "ipv6"),
    "quantum":           ("tunnel", "set", "quantum-resistant"),
    "daita":             ("tunnel", "set", "daita"),
    "daita_direct_only": ("tunnel", "set", "daita-direct-only"),
    "multihop":          ("relay", "set", "multihop"),
    "beta":              ("beta-program", "set"),
}


def set_flag(name: str, on: bool) -> None:
    if name == "allow_lan":
        _run("lan", "set", "allow" if on else "block")
        return
    if name not in _FLAGS:
        raise MullvadError(f"Unknown setting: {name}")
    _run(*_FLAGS[name], "on" if on else "off")


def set_dns_blockers(blockers: dict[str, bool]) -> None:
    """Mullvad's DNS with content blockers (also turns custom DNS off)."""
    flags = [f"--block-{k.replace('_', '-')}" for k in DNS_BLOCKERS if blockers.get(k)]
    _run("dns", "set", "default", *flags)


def set_custom_dns(servers: list[str]) -> None:
    clean = []
    for s in servers:
        s = s.strip()
        if not s:
            continue
        try:
            clean.append(str(ipaddress.ip_address(s)))
        except ValueError:
            raise MullvadError(f"Not an IP address: {s}")
    if not clean:
        raise MullvadError("Enter at least one DNS server address.")
    _run("dns", "set", "custom", *clean)


def set_obfuscation(mode: str) -> None:
    if mode not in OBFUSCATION_MODES:
        raise MullvadError(f"Unknown anti-censorship mode: {mode}")
    _run("anti-censorship", "set", "mode", mode)


def set_ip_version(v: str) -> None:
    if v not in IP_VERSIONS:
        raise MullvadError(f"Unknown IP version: {v}")
    _run("relay", "set", "ip-version", v)


def set_mtu(mtu: int | None) -> None:
    if mtu is None:
        _run("tunnel", "set", "mtu", "any")
        return
    if not isinstance(mtu, int) or not 1280 <= mtu <= 1420:
        raise MullvadError("MTU must be between 1280 and 1420.")
    _run("tunnel", "set", "mtu", str(mtu))


def set_ownership(v: str) -> None:
    if v not in OWNERSHIP:
        raise MullvadError(f"Unknown ownership filter: {v}")
    _run("relay", "set", "ownership", v)


def set_providers(names: list[str], known: list[str]) -> None:
    """Only these hosting providers; [] means any."""
    if not names:
        _run("relay", "set", "provider", "any")
        return
    bad = [n for n in names if n not in known]
    if bad:
        raise MullvadError(f"Unknown provider: {bad[0]}")
    _run("relay", "set", "provider", *names)


def _location_args(country: str, city: str = "", hostname: str = "") -> list[str]:
    if hostname and not city and not country:
        if not _HOST.match(hostname):
            raise MullvadError(f"Invalid relay name: {hostname!r}")
        return [hostname]
    args = []
    for code in (country, city):
        if code:
            if not _CODE.match(code):
                raise MullvadError(f"Invalid location code: {code!r}")
            args.append(code)
    if hostname:
        if not _HOST.match(hostname):
            raise MullvadError(f"Invalid relay name: {hostname!r}")
        args.append(hostname)
    if not args:
        raise MullvadError("Choose a location.")
    return args


def set_entry_location(country: str, city: str = "", hostname: str = "") -> None:
    _run("relay", "set", "entry", "location", *_location_args(country, city, hostname))


def set_custom_list(name: str, known: list[str]) -> None:
    if name not in known:
        raise MullvadError(f"Unknown custom list: {name}")
    _run("relay", "set", "custom-list", name)


# ── account and devices ───────────────────────────────────────────────────────

def devices() -> list[str]:
    out = _run("account", "list-devices", timeout=30)
    lines = [l.strip() for l in out.splitlines()]
    return [l for l in lines if l and not l.endswith(":")]


def revoke_device(name: str, known: list[str]) -> None:
    if name not in known:
        raise MullvadError(f"Unknown device: {name}")
    _run("account", "revoke-device", name, timeout=30)


def create_account() -> None:
    _run("account", "create", timeout=30)


def redeem(voucher: str) -> None:
    # The CLI takes the code only as an argument (no stdin), so it is visible
    # in /proc for the second or two the command runs.  Accepted: a voucher is
    # spent the moment this call succeeds.
    v = re.sub(r"[\s-]+", "", voucher).upper()
    if not re.fullmatch(r"[0-9A-Z]{16}", v):
        raise MullvadError("A voucher code is 16 letters and digits.")
    _run("account", "redeem", v, timeout=30)


def version() -> str:
    try:
        out = _run("version")
    except MullvadError:
        return ""
    for line in out.splitlines():
        key, _, val = line.partition(":")
        if key.strip() == "Current version":
            return val.strip()
    return ""


def reset_settings() -> None:
    """Mullvad's own "reset settings": the account and logs stay."""
    _run("reset-settings", "--assume-yes", timeout=30)


# ── split tunneling ───────────────────────────────────────────────────────────

def excluded_pids() -> list[int]:
    try:
        out = _run("split-tunnel", "list")
    except MullvadError:
        return []
    return [int(t) for t in re.findall(r"^\s*(\d+)\s*$", out, re.M)]


def unexclude(pid: int) -> None:
    _run("split-tunnel", "delete", str(int(pid)))


def launch_excluded_desktop(path: str) -> str:
    """Start an installed app (its .desktop file) outside the tunnel; returns its name."""
    from core.torify.launcher import LaunchError, parse_desktop
    try:
        name, argv = parse_desktop(path)
    except LaunchError as exc:
        raise MullvadError(str(exc))
    launch_excluded(argv)
    return name


def launch_excluded(argv: list[str]) -> None:
    """Start a program outside the tunnel (Mullvad's ``mullvad-exclude``)."""
    exe = shutil.which("mullvad-exclude")
    if not exe:
        raise MullvadError("mullvad-exclude is not installed.")
    if not argv or not isinstance(argv, list):
        raise MullvadError("Nothing to launch.")
    subprocess.Popen([exe, *argv], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
