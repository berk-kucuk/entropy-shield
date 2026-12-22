"""Domain split tunneling: chosen domains leave outside Mullvad or Tor.

Runs in the root daemon.  A firewall sees addresses, never names, so the names
are learned where they become addresses: every DNS *reply* that reaches this
machine passes through an NFQUEUE, and when it answers for a chosen domain (or
a subdomain) its addresses are added to an nftables set BEFORE the reply is
handed on.  The app cannot connect before the address is known, so not even
the first connection takes the wrong path.  A periodic lookup of the domains
themselves covers answers that were already cached.

What happens to a new connection to such an address depends on the mode:

  mullvad  it gets the two marks Mullvad documents for this purpose
           (mullvad.net/help/split-tunneling-with-linux-advanced): the
           connection mark lets it through Mullvad's firewall, the packet mark
           routes it past the tunnel.  This is what mullvad-exclude uses too.
  entropy  it gets our own connection mark, which core.firewall's Tor rules
           let through.  Without this table there is no mark, so everything
           goes through Tor: a failure here never opens a leak.  Apps started
           with core.direct are recognised by their cgroup, the same way.

Only connections are marked, at their first packet, so one that is open keeps
its way when an address expires.  Browsers keep connections open for minutes,
though, so when the user changes the list, the open connections to the domains
added or removed are closed: the app opens them again, now the right way.

Limits, all inherent to working on addresses: other sites on the same address
(a shared CDN) are let out too, and an app that resolves names itself over
DNS-over-HTTPS is only covered by the periodic lookup.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from typing import Callable, Iterable

TABLE = "entropy-split"
QUEUE = 5363
STATE_FILE = "/var/lib/entropy-shield/split.json"

# Mullvad's own constants, from its split tunneling guide.
MULLVAD_CT_MARK = 0x00000F41
MULLVAD_FW_MARK = 0x6D6F6C65
# Ours, for connections core.firewall lets past Tor.
DIRECT_CT_MARK = 0x00000E5F

MAX_DOMAINS = 200
_MAX_ADDRS = 8192
_MIN_KEEP = 3600            # keep an address at least this long (apps cache too)
_MAX_KEEP = 24 * 3600
_REFRESH = 300              # look the domains up again this often
_TICK = 15                  # check our table and the IPv6 uplink this often

DIRECT_SLICE = "entropydirect.slice"
_CGROUP_ROOT = "/sys/fs/cgroup"

_LABEL = re.compile(r"^[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?$")


# ── domain names ──────────────────────────────────────────────────────────────

def clean_domain(text: object) -> str | None:
    """"https://www.Example.com/x" → "www.example.com"; None if not a domain.

    The result is plain ASCII letters, digits, '-', '_' and '.', safe in a
    ruleset, a shell file and a proxy exception list.
    """
    if not isinstance(text, str) or len(text) > 2048:
        return None
    s = text.strip().lower()
    s = re.sub(r"^[a-z][a-z0-9+.-]*://", "", s)
    s = re.split(r"[/?#\s]", s, maxsplit=1)[0].rsplit("@", 1)[-1]
    s = re.sub(r":\d*$", "", s)
    s = s.removeprefix("*.").strip(".")
    if not s:
        return None
    if not s.isascii():
        try:
            s = s.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    labels = s.split(".")
    if len(s) > 253 or len(labels) < 2 or not all(_LABEL.match(x) for x in labels):
        return None
    if labels[-1].isdigit() or labels[-1] in ("onion", "i2p", "local", "localhost"):
        return None         # an IP address, or a name that has no clearnet address
    return s


def clean_domains(values: object) -> list[str]:
    """Valid, unique domains; one already covered by a parent is dropped."""
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    for v in values:
        d = clean_domain(v)
        if d and d not in out:
            out.append(d)
    names = set(out)
    return [d for d in out if match(d.split(".", 1)[1], names) is None][:MAX_DOMAINS]


def match(name: str, domains: "set[str] | dict") -> str | None:
    """The chosen domain that *name* is, or is a subdomain of."""
    labels = name.lower().rstrip(".").split(".")
    for i in range(len(labels) - 1):
        d = ".".join(labels[i:])
        if d in domains:
            return d
    return None


def usable(addr: str) -> bool:
    """Only public addresses: a DNS answer must never open a path to the LAN,
    the tunnel's own resolver or Tor's virtual .onion range."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


# ── DNS replies ───────────────────────────────────────────────────────────────

def _read_name(msg: bytes, pos: int) -> tuple[str, int]:
    labels, end, hops = [], -1, 0
    while True:
        n = msg[pos]
        if n & 0xC0 == 0xC0:
            if end < 0:
                end = pos + 2
            pos = ((n & 0x3F) << 8) | msg[pos + 1]
            hops += 1
            if hops > 32:
                raise ValueError("compression loop")
        elif n & 0xC0:
            raise ValueError("bad label")
        elif n == 0:
            return ".".join(labels), (end if end >= 0 else pos + 1)
        else:
            labels.append(msg[pos + 1:pos + 1 + n].decode("ascii", "replace"))
            pos += 1 + n
            if len(labels) > 128:
                raise ValueError("name too long")


def parse_reply(msg: bytes) -> tuple[str, list[tuple[str, int]]] | None:
    """(question name, [(address, ttl)]) of a DNS reply; None for anything else."""
    try:
        _id, flags, qd, an = struct.unpack_from("!4H", msg)
        if not flags & 0x8000 or flags & 0x000F or qd != 1 or not an:
            return None
        qname, pos = _read_name(msg, 12)
        pos += 4
        out = []
        for _ in range(min(an, 256)):
            _owner, pos = _read_name(msg, pos)
            rtype, rclass, ttl, rdlen = struct.unpack_from("!HHIH", msg, pos)
            pos += 10
            rdata = msg[pos:pos + rdlen]
            pos += rdlen
            if rclass == 1 and (rtype, len(rdata)) in ((1, 4), (28, 16)):
                out.append((str(ipaddress.ip_address(rdata)), ttl & 0x7FFFFFFF))
        return (qname, out) if out else None
    except (struct.error, IndexError, ValueError):
        return None


def udp_payload(packet: bytes) -> bytes | None:
    """The UDP payload of a raw IP packet."""
    try:
        version = packet[0] >> 4
        if version == 4:
            if packet[9] != 17:
                return None
            pos = (packet[0] & 0x0F) * 4
        elif version == 6:
            if packet[6] != 17:
                return None
            pos = 40
        else:
            return None
        return packet[pos + 8:] or None
    except IndexError:
        return None


# ── NFQUEUE over raw netlink ──────────────────────────────────────────────────

_NLM_F_REQUEST = 1
_NFQ = 3 << 8                       # NFNL_SUBSYS_QUEUE
_PACKET, _VERDICT, _CONFIG = _NFQ | 0, _NFQ | 1, _NFQ | 2


def _attr(kind: int, data: bytes) -> bytes:
    return struct.pack("=HH", 4 + len(data), kind) + data + b"\0" * (-len(data) % 4)


class _Queue:
    """One NFQUEUE.  Every packet is accepted; *on_packet* only looks at it.

    If this process stalls or dies the kernel accepts packets by itself ("fail
    open" plus the rule's `bypass`), so DNS never depends on us.
    """

    def __init__(self, num: int, on_packet: Callable[[bytes], None]):
        self._num = num
        self._on_packet = on_packet
        self.alive = True
        s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 12)   # NETLINK_NETFILTER
        try:
            s.bind((0, 0))
            s.setsockopt(270, 5, 1)                                 # NETLINK_NO_ENOBUFS
            self._sock = s
            self._config(_attr(1, struct.pack("!BBH", 1, 0, 0)))    # bind
            self._config(_attr(2, struct.pack("!IB", 4096, 2)))     # copy packet
            self._config(_attr(3, struct.pack("!I", 1024)))         # queue length
            self._config(_attr(4, struct.pack("!I", 1))             # fail open
                         + _attr(5, struct.pack("!I", 1)))
        except OSError:
            s.close()
            raise
        s.settimeout(None)
        threading.Thread(target=self._loop, name="split-dns", daemon=True).start()

    def _message(self, kind: int, body: bytes, ack: bool = False) -> bytes:
        body = struct.pack("!BBH", 0, 0, self._num) + body
        flags = _NLM_F_REQUEST | (4 if ack else 0)
        return struct.pack("=IHHII", 16 + len(body), kind, flags, 0, 0) + body

    def _config(self, attrs: bytes) -> None:
        self._sock.send(self._message(_CONFIG, attrs, ack=True))
        self._sock.settimeout(3)
        while True:
            reply = self._sock.recv(65536)
            if struct.unpack_from("=H", reply, 4)[0] == 2:          # NLMSG_ERROR
                err = -struct.unpack_from("=i", reply, 16)[0]
                if err:
                    raise OSError(err, "nfqueue: " + os.strerror(err))
                return

    def _loop(self) -> None:
        try:
            while True:
                try:
                    data = self._sock.recv(1 << 17)
                except OSError:
                    return
                self._handle(data)
        finally:
            self.alive = False
            self._sock.close()

    def _handle(self, data: bytes) -> None:
        pos = 0
        while pos + 16 <= len(data):
            length, kind = struct.unpack_from("=IH", data, pos)
            if length < 16:
                return
            if kind == _PACKET:
                self._packet(data[pos + 20:pos + length])
            pos += (length + 3) & ~3

    def _packet(self, attrs: bytes) -> None:
        pid = payload = None
        pos = 0
        while pos + 4 <= len(attrs):
            length, kind = struct.unpack_from("=HH", attrs, pos)
            if length < 4:
                break
            kind &= 0x3FFF
            if kind == 1:
                pid = attrs[pos + 4:pos + 8]
            elif kind == 10:
                payload = attrs[pos + 4:pos + length]
            pos += (length + 3) & ~3
        if pid is None:
            return
        try:
            if payload:
                self._on_packet(payload)
        except Exception as exc:  # noqa: BLE001 - DNS must go on whatever happens
            print(f"[SPLIT] {exc}", flush=True)
        finally:
            try:
                self._sock.send(self._message(
                    _VERDICT, _attr(2, struct.pack("!I", 1) + pid)))   # NF_ACCEPT
            except OSError:
                pass


# ── ruleset ───────────────────────────────────────────────────────────────────

def slice_path(uid: int) -> str:
    """The cgroup of apps that *uid* started outside Tor, relative to the root."""
    return f"user.slice/user-{int(uid)}.slice/user@{int(uid)}.service/{DIRECT_SLICE}"


def _slice_id(uid: int | None) -> int | None:
    if not uid:
        return None
    try:
        return os.stat(os.path.join(_CGROUP_ROOT, slice_path(uid))).st_ino
    except OSError:
        return None


def build_rules(mode: str, addrs: Iterable[str], dns_ports: Iterable[int],
                v6_uplink: bool, app_uid: int | None = None) -> str:
    """The whole table, replacing any earlier one in a single transaction."""
    v4, v6 = [], []
    for a in addrs:
        ip = ipaddress.ip_address(a)
        (v4 if ip.version == 4 else v6).append(str(ip))
    ports = ", ".join(str(int(p)) for p in sorted(set(dns_ports)))

    def _set(name: str, kind: str, items: list[str]) -> list[str]:
        body = [f"        elements = {{ {', '.join(items)} }}"] if items else []
        return [f"    set {name} {{", f"        type {kind}", *body, "    }"]

    lines = [f"table inet {TABLE}", f"delete table inet {TABLE}",
             f"table inet {TABLE} {{",
             *_set("v4", "ipv4_addr", v4), *_set("v6", "ipv6_addr", v6),
             # Only replies to this machine's own lookups: an unsolicited
             # packet must not be able to add an address.
             "    chain dns {",
             "        type filter hook input priority 10; policy accept;",
             f"        udp sport {{ {ports} }} ct state established "
             f"queue flags bypass to {QUEUE}",
             "    }"]
    if not v6_uplink:
        # No IPv6 outside the tunnel: say so at once, and the app uses IPv4.
        lines += ["    chain no_v6 {",
                  "        type filter hook output priority -151; policy accept;",
                  "        ct state new ip6 daddr @v6 meta l4proto tcp reject with tcp reset",
                  "        ct state new ip6 daddr @v6 reject",
                  "    }"]
    if mode == "mullvad":
        ct = f"0x{MULLVAD_CT_MARK:08x}"
        lines += [
            # Between -200 and 0, as Mullvad's guide requires; "route" makes
            # the kernel look the route up again once the mark is set.
            "    chain out {",
            "        type route hook output priority -50; policy accept;",
            f"        ct state new ip daddr @v4 ct mark set {ct}",
            f"        ct state new ip6 daddr @v6 ct mark set {ct}",
            f"        ct mark {ct} meta mark set 0x{MULLVAD_FW_MARK:08x}",
            "    }"]
    else:
        ct = f"0x{DIRECT_CT_MARK:08x}"
        lines += [
            # Before core.firewall's NAT chain (-100), which reads the mark.
            "    chain out {",
            "        type filter hook output priority -150; policy accept;",
            f"        ct state new ip daddr @v4 ct mark set {ct}",
            f"        ct state new ip6 daddr @v6 ct mark set {ct}"]
        if app_uid:
            path = slice_path(app_uid)
            level = path.count("/") + 1
            lines.append('        oifname != "lo" ct state new socket cgroupv2 '
                         f'level {level} "{path}" ct mark set {ct}')
        lines.append("    }")
    return "\n".join([*lines, "}", ""])


def _nft(script: str) -> None:
    r = subprocess.run(["nft", "-f", "-"], input=script, text=True,
                       capture_output=True, timeout=10)
    if r.returncode != 0:
        raise RuntimeError((r.stderr.strip().splitlines() or ["nft failed"])[0])


def _table_loaded() -> bool:
    return subprocess.run(["nft", "list", "chain", "inet", TABLE, "out"],
                          capture_output=True, timeout=10).returncode == 0


def remove_table() -> None:
    """Delete the table, whoever left it; safe when there is none."""
    try:
        subprocess.run(["nft", "delete", "table", "inet", TABLE],
                       capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _v6_uplink() -> bool:
    """Is there an IPv6 way out that is not a tunnel?"""
    from core.firewall import _TUNNEL_PREFIXES
    try:
        r = subprocess.run(["ip", "-6", "-o", "route", "show", "default", "table", "main"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    for line in r.stdout.splitlines():
        cols = line.split()
        if line.startswith("default") and "dev" in cols[:-1]:
            if not cols[cols.index("dev") + 1].startswith(_TUNNEL_PREFIXES):
                return True
    return False


def cached_answers(domains: "set[str]", raw: str) -> list[tuple[str, list[tuple[str, int]]]]:
    """What systemd-resolved has cached for *domains* and their subdomains,
    from ``resolvectl show-cache --json=short``: the addresses apps are
    connected to right now, which a new lookup need not return."""
    names: dict[str, list[tuple[str, int]]] = {}
    alias: dict[str, str] = {}
    for line in raw.splitlines():
        try:
            scopes = json.loads(line)
        except ValueError:
            continue
        for scope in scopes if isinstance(scopes, list) else [scopes]:
            try:
                entries = [(e["key"]["name"], rr["rr"]) for e in scope.get("cache") or []
                           for rr in e.get("rrs") or []]
            except (AttributeError, KeyError, TypeError):
                continue
            for name, rr in entries:
                try:
                    if rr["key"]["type"] == 5:
                        alias[name] = rr["name"]
                    elif rr["key"]["type"] in (1, 28):
                        addr = str(ipaddress.ip_address(bytes(rr["address"])))
                        names.setdefault(name, []).append((addr, _MIN_KEEP))
                except (KeyError, TypeError, ValueError):
                    continue
    out = []
    for name in {*names, *alias}:
        if match(name, domains) is None:
            continue
        target, hops = name, 0
        while target not in names and target in alias and hops < 16:
            target, hops = alias[target], hops + 1
        if target in names:
            out.append((name, names[target]))
    return out


def cut(addrs: Iterable[str]) -> None:
    """Close the open connections to *addrs*, so that they start again under
    the current rules.  Best effort."""
    addrs = sorted(addrs)
    try:
        for i in range(0, len(addrs), 50):
            expr: list[str] = []
            for a in addrs[i:i + 50]:
                expr += ["or"] * bool(expr) + ["dst", f"[{a}]" if ":" in a else a]
            subprocess.run(["ss", "-K", "-H", "-t", "-n", *expr],
                           capture_output=True, timeout=10)
        # UDP (QUIC) has nothing to close: forgetting the connection makes its
        # next packet a new one.
        for a in addrs:
            subprocess.run(["conntrack", "-D", "-f", "ipv6" if ":" in a else "ipv4",
                            "-p", "udp", "-d", a], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


# ── the manager ───────────────────────────────────────────────────────────────

class SplitManager:
    """Owns the table, the DNS queue and the learned addresses.

    The Mullvad list outlives the app (Mullvad's tunnel does too), so it is
    kept in STATE_FILE and applied again when the daemon starts.  A Tor session
    replaces it for as long as it runs.
    """

    def __init__(self, log: Callable[[str], None], state_file: str = STATE_FILE):
        self._log = log
        self._state_file = state_file
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._queue: _Queue | None = None
        self._mode = ""                              # "" (off) | mullvad | entropy
        self._session = False                        # a Tor session is up
        self._domains: dict[str, set[str]] = {}      # domain → addresses seen
        self._addrs: dict[str, float] = {}           # address → expiry
        self._fresh: set[str] = set()                # just added by the user
        self._ports: tuple[int, ...] = (53,)
        self._uid: int | None = None
        self._slice: int | None = None
        self._v6 = False
        self._mullvad: list[str] = []
        self._error = ""

    # ── public ────────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Daemon start: bring the saved Mullvad list back."""
        try:
            with open(self._state_file, encoding="utf-8") as f:
                self._mullvad = clean_domains(json.load(f).get("mullvad"))
        except (OSError, ValueError, AttributeError):
            self._mullvad = []
        self.leave_entropy()

    def set_mullvad(self, domains: list[str]) -> None:
        with self._lock:
            self._mullvad = clean_domains(domains)
            self._save()
            if not self._session:
                self._change(self._use_mullvad, self._mullvad)

    def enter_entropy(self, domains: list[str], uid: int | None,
                      dns_ports: Iterable[int]) -> None:
        """A Tor session is up, or its list changed."""
        with self._lock:
            wanted = clean_domains(domains)

            def go() -> None:
                self._apply("entropy", wanted, uid, (53, *dns_ports))
            if self._session:
                self._change(go, wanted)
            else:
                self._session = True        # connecting: nothing is open yet
                go()

    def leave_entropy(self) -> None:
        """No Tor session: back to the Mullvad list."""
        with self._lock:
            self._session = False
            self._use_mullvad()

    def stop(self) -> None:
        """Daemon stop: nothing would learn addresses any more, so everything
        goes back into the tunnel."""
        self._apply("", [], None, (53,))

    def status(self) -> dict:
        with self._lock:
            return {"mode": self._mode, "error": self._error,
                    "domains": {d: len(a) for d, a in self._domains.items()}}

    # ── applying ──────────────────────────────────────────────────────────────

    def _save(self) -> None:
        """Which sites someone visits outside the VPN is private: root only."""
        try:
            if not self._mullvad:
                if os.path.exists(self._state_file):
                    os.unlink(self._state_file)
                return
            folder = os.path.dirname(self._state_file)
            os.makedirs(folder, mode=0o700, exist_ok=True)
            tmp = self._state_file + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"mullvad": self._mullvad}, f)
            os.replace(tmp, self._state_file)
        except OSError as exc:
            self._log(f"[SPLIT] Could not save the domain list: {exc}")

    def _use_mullvad(self) -> None:
        on = bool(self._mullvad) and shutil.which("mullvad") is not None
        self._apply("mullvad" if on else "", self._mullvad if on else [], None, (53,))

    def _change(self, go: Callable[[], None], wanted: list[str]) -> None:
        """The user edited the list in use: *go* applies it.  Open connections
        to removed domains are closed now, those to new ones as soon as their
        addresses are known (_first_pass).  Lock held."""
        before = set(self._addrs)
        self._fresh = {d for d in wanted if d in self._fresh or d not in self._domains}
        go()
        cut(before - set(self._addrs))

    def _apply(self, mode: str, domains: list[str], uid: int | None,
               ports: tuple[int, ...]) -> None:
        with self._lock:
            same = mode == self._mode
            self._mode = mode
            self._ports = ports
            self._uid = uid
            self._domains = {d: (self._domains.get(d, set()) if same else set())
                             for d in domains}
            self._forget_unused()
            self._error = ""
            if not mode or not (domains or _slice_id(uid)):
                self._mode = ""
                remove_table()
                self._wake.set()
                return
            try:
                self._load()
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                self._fail(exc)
                return
            if domains:
                self._log(f"[SPLIT] {len(domains)} domain(s) go outside "
                          + ("Mullvad." if mode == "mullvad" else "Tor."))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="split-refresh",
                                                daemon=True)
                self._thread.start()
            self._wake.set()

    def _fail(self, exc: Exception) -> None:
        self._error = str(exc)
        self._log(f"[SPLIT] Not active, everything stays in the tunnel: {exc}")
        remove_table()

    def _load(self) -> None:
        """(Re)load the table from the current state.  Lock held."""
        self._slice = _slice_id(self._uid)
        self._v6 = _v6_uplink()
        if self._queue is None or not self._queue.alive:
            # Kept once open: without the table no packet reaches it.
            self._queue = _Queue(QUEUE, self._on_packet)
        _nft(build_rules(self._mode, self._addrs, self._ports, self._v6,
                         self._uid if self._slice else None))

    # ── learning ──────────────────────────────────────────────────────────────

    def _on_packet(self, packet: bytes) -> None:
        payload = udp_payload(packet)
        reply = parse_reply(payload) if payload else None
        if reply is not None:
            self._learn(*reply)

    def _learn(self, name: str, answers: list[tuple[str, int]]) -> None:
        domain = match(name, self._domains)
        if domain is None:
            return
        with self._lock:
            seen = self._domains.get(domain)
            if seen is None or not self._mode:
                return
            now = time.monotonic()
            new = []
            for addr, ttl in answers:
                if not usable(addr):
                    continue
                if addr not in self._addrs:
                    if len(self._addrs) >= _MAX_ADDRS:
                        continue
                    new.append(addr)
                self._addrs[addr] = max(self._addrs.get(addr, 0),
                                        now + min(max(ttl, _MIN_KEEP), _MAX_KEEP))
                seen.add(addr)
            if new:
                self._elements("add", new)

    def _elements(self, verb: str, addrs: list[str]) -> None:
        script = ""
        for name, version in (("v4", 4), ("v6", 6)):
            part = [a for a in addrs if ipaddress.ip_address(a).version == version]
            if part:
                script += f"{verb} element inet {TABLE} {name} {{ {', '.join(part)} }}\n"
        try:
            _nft(script)
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            pass        # the table is gone; _check() loads it with every address

    def _forget_unused(self) -> list[str]:
        """Drop expired addresses and those no chosen domain has any more."""
        now = time.monotonic()
        wanted = set().union(*self._domains.values()) if self._domains else set()
        old = [a for a, exp in self._addrs.items() if exp < now or a not in wanted]
        for a in old:
            del self._addrs[a]
            for seen in self._domains.values():
                seen.discard(a)
        return old

    # ── background ────────────────────────────────────────────────────────────

    def _run(self) -> None:
        next_lookup, wait, first = 0.0, 20.0, True
        while True:
            if self._wake.wait(_TICK):
                self._wake.clear()
                next_lookup, wait, first = 0.0, 20.0, True
            with self._lock:
                if not self._mode:
                    self._thread = None
                    return
                domains = list(self._domains)
            if time.monotonic() >= next_lookup:
                if first:
                    first = False
                    self._first_pass(domains)
                else:
                    self._lookup(domains)
                # Offline, or Mullvad still connecting: try again soon, but do
                # not hammer a name that simply does not exist.
                with self._lock:
                    missing = any(not a for a in self._domains.values())
                next_lookup = time.monotonic() + (wait if missing else _REFRESH)
                wait = min(wait * 2, _REFRESH)
            try:
                self._check()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                self._log(f"[SPLIT] {exc}")

    def _first_pass(self, domains: list[str]) -> None:
        """A list was just applied: learn what apps already know, move the
        open connections of new domains over, then empty the resolver's cache
        so that every later answer passes the queue."""
        try:
            r = subprocess.run(["resolvectl", "show-cache", "--json=short"],
                               capture_output=True, text=True, timeout=10)
            known = cached_answers(set(domains), r.stdout) if r.returncode == 0 else []
        except (OSError, subprocess.TimeoutExpired):
            known = []
        for name, answers in known:
            self._learn(name, answers)
        self._lookup(domains)
        with self._lock:
            if self._wake.is_set():
                return              # the list changed again: the next pass does it
            move = set().union(*(self._domains.get(d, set()) for d in self._fresh))
            self._fresh = set()
        cut(move)
        try:
            subprocess.run(["resolvectl", "flush-caches"], capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _lookup(self, domains: list[str]) -> None:
        for d in domains:
            for name in (d, "www." + d):
                if self._wake.is_set():
                    return          # the list changed: start over
                try:
                    infos = socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)
                except (OSError, UnicodeError):
                    continue
                self._learn(name, [(i[4][0], _MIN_KEEP) for i in infos])

    def _check(self) -> None:
        """Expire addresses; reload when the table, the IPv6 uplink or the app
        cgroup changed under us."""
        with self._lock:
            if not self._mode:
                return
            old = self._forget_unused()
            stale = (self._slice != _slice_id(self._uid) or self._v6 != _v6_uplink()
                     or not _table_loaded())
            if stale:
                try:
                    self._load()
                    self._error = ""
                except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                    if str(exc) != self._error:
                        self._fail(exc)
            elif old:
                self._elements("delete", old)


_manager: SplitManager | None = None


def manager() -> SplitManager:
    """The daemon's one instance."""
    global _manager
    if _manager is None:
        _manager = SplitManager(lambda m: print(m, flush=True))
    return _manager
