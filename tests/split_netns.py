"""Run by test_split.py inside its own user + network namespace.

A second namespace plays the internet: a DNS server and two web servers.  It
is reached over two links, "tun0" (the tunnel, default route) and "up0" (the
normal connection), so the address a server sees tells which way was taken.
Prints one JSON object with what happened.
"""
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import firewall, split  # noqa: E402

SPLIT_IP, OTHER_IP, DNS_IP = "93.184.216.34", "151.101.1.140", "10.64.0.1"
ZONE = {"cdn.example.com": SPLIT_IP, "other.org": OTHER_IP, "lan.example.com": "192.168.7.7"}


def sh(cmd):
    subprocess.run(cmd, shell=True, check=True, capture_output=True, text=True)


def serve_dns(ip, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, port))

    def loop():
        while True:
            q, peer = s.recvfrom(2048)
            name, end = split._read_name(q, 12)
            addr = ZONE.get(name, "0.0.0.0")
            s.sendto(q[:2] + struct.pack("!5H", 0x8180, 1, 1, 0, 0) + q[12:end + 4]
                     + b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4)
                     + socket.inet_aton(addr), peer)
    threading.Thread(target=loop, daemon=True).start()


def serve_tcp(ip, port, answer=None):
    s = socket.create_server((ip, port))

    def loop():
        while True:
            c, peer = s.accept()
            c.sendall((answer or peer[0]).encode())
            c.close()
    threading.Thread(target=loop, daemon=True).start()


def serve_kept(ip, port):
    """Says who the peer is each time it is asked, on one connection."""
    s = socket.create_server((ip, port))

    def talk(c, who):
        try:
            while c.recv(1):
                c.sendall(who.encode())
        except OSError:
            pass                    # closed on us, as intended

    def loop():
        while True:
            c, peer = s.accept()
            threading.Thread(target=talk, args=(c, peer[0]), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()


def query(name, server):
    q = (struct.pack("!6H", 7, 0x0100, 1, 0, 0, 0)
         + b"".join(bytes([len(x)]) + x.encode() for x in name.split("."))
         + b"\0" + struct.pack("!HH", 1, 1))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(3)
        s.sendto(q, (server, 53))
        return split.parse_reply(s.recv(2048))


class Kept:
    """A connection held open, as a browser does between page loads."""

    def __init__(self, ip):
        self.s = socket.create_connection((ip, 80), timeout=2)

    def way(self):
        try:
            self.s.sendall(b"?")
            got = self.s.recv(64).decode()
        except OSError:
            return "closed"
        return {"10.0.1.1": "tun", "10.0.2.1": "up"}.get(got, got or "closed")


def way(ip):
    """"tun", "up" or "tor", as seen by the server."""
    try:
        with socket.create_connection((ip, 443), timeout=3) as c:
            got = c.recv(64).decode()
    except OSError as exc:
        return f"failed: {exc}"
    return {"10.0.1.1": "tun", "10.0.2.1": "up"}.get(got, got)


def internet():
    print("ready", flush=True)
    sys.stdin.readline()
    sh("ip link set lo up; ip addr add 10.0.1.2/24 dev tun1; ip addr add 10.0.2.2/24 dev up1;"
       "ip link set tun1 up; ip link set up1 up;"
       f"for a in {SPLIT_IP} {OTHER_IP} {DNS_IP}; do ip addr add $a/32 dev lo; done")
    serve_dns(DNS_IP, 53)
    for ip in (SPLIT_IP, OTHER_IP):
        serve_tcp(ip, 443)
        serve_kept(ip, 80)
    print("ready", flush=True)
    sys.stdin.readline()


def main():
    app_uid = int(sys.argv[1]) if len(sys.argv) > 1 else None
    out = {}
    peer = subprocess.Popen(["unshare", "-n", sys.executable, __file__, "--internet"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    peer.stdout.readline()
    sh("ip link set lo up;"
       f"ip link add tun0 type veth peer name tun1 netns {peer.pid};"
       f"ip link add up0 type veth peer name up1 netns {peer.pid};"
       "ip addr add 10.0.1.1/24 dev tun0; ip addr add 10.0.2.1/24 dev up0;"
       "ip link set tun0 up; ip link set up0 up;"
       # Mullvad's routing: everything into the tunnel unless marked.
       "ip route add default via 10.0.2.2;"
       "ip route add default via 10.0.1.2 table 77;"
       "ip rule add not fwmark 0x6d6f6c65 table 77;"
       "ip rule add table main suppress_prefixlength 0")
    for key in ("all", "default", "tun0", "up0"):
        try:
            sh(f"echo 0 > /proc/sys/net/ipv4/conf/{key}/rp_filter")
        except subprocess.CalledProcessError:
            pass
    peer.stdin.write("\n")
    peer.stdin.flush()
    peer.stdout.readline()
    time.sleep(0.2)
    # Mullvad's firewall, reduced to what matters here: only the tunnel and
    # split traffic may leave, and split traffic is masqueraded.
    split._nft("""table inet mullvad {
      chain output { type filter hook output priority 0; policy drop;
        oifname "lo" accept
        ct mark 0xf41 accept
        oifname "tun0" accept
      }
      chain nat { type nat hook postrouting priority 100;
        oifname "tun0" ct mark 0xf41 drop
        oifname != "lo" ct mark 0xf41 masquerade
      }
    }""")

    state = os.path.join(os.environ["SPLIT_TMP"], "lib", "split.json")
    real_run = subprocess.run
    # Looking example.com up gives the address the open page is connected to.
    def lookup(self, domains):
        if self._fresh:
            self._learn("example.com", [(SPLIT_IP, 60)])
    with mock.patch.object(split.SplitManager, "_lookup", lookup), \
            mock.patch.object(split.SplitManager, "_run", lambda self: None), \
            mock.patch.object(split.shutil, "which", lambda n: "/usr/bin/" + n), \
            mock.patch.object(split.subprocess, "run", lambda c, *a, **k: (
                mock.Mock(returncode=1, stdout="") if c[0] == "resolvectl" else real_run(c, *a, **k))):
        m = split.SplitManager(lambda _m: None, state)
        out["before"] = way(SPLIT_IP)
        m.set_mullvad(["example.com"])
        out["error"] = m.status()["error"]
        out["unresolved"] = way(SPLIT_IP)
        out["reply"] = query("cdn.example.com", DNS_IP)[1][0][0]
        out["mullvad_split"] = way(SPLIT_IP)          # the very first connection
        query("other.org", DNS_IP)
        out["mullvad_other"] = way(OTHER_IP)
        query("lan.example.com", DNS_IP)
        out["counts"] = m.status()["domains"]
        out["mode"] = oct(os.stat(state).st_mode & 0o777)
        # Changing the list acts on connections that are already open.
        m.set_mullvad([])
        page, other = Kept(SPLIT_IP), Kept(OTHER_IP)
        out["kept_before"] = page.way()
        m.set_mullvad(["example.com"])
        m._wake.clear()          # as _run, stubbed out here, does first
        m._first_pass(["example.com"])
        out["kept_added"] = [page.way(), Kept(SPLIT_IP).way(), other.way()]
        page = Kept(SPLIT_IP)
        m.set_mullvad([])
        out["kept_removed"] = [page.way(), Kept(SPLIT_IP).way(), other.way()]
        m.set_mullvad(["example.com"])
        query("cdn.example.com", DNS_IP)
        # A lost table comes back with the addresses already learned.
        split.remove_table()
        m._check()
        out["after_flush"] = way(SPLIT_IP)
        # A new daemon remembers the list.
        m2 = split.SplitManager(lambda _m: None, state)
        m2._use_mullvad = lambda: None
        m2.start()
        out["saved"] = m2._mullvad

        # Tor session: no Mullvad, Tor's ports are stand-ins on this side.
        split._nft("delete table inet mullvad")
        sh("ip rule del not fwmark 0x6d6f6c65 table 77")
        serve_tcp("127.0.0.1", 9040, "tor")
        serve_dns("127.0.0.1", 5300)
        with mock.patch.object(firewall, "_per_app_rules", lambda: ([], [])):
            split._nft(firewall._nft_build(True, False, 9040, 5300, 5380, "43"))
        m.enter_entropy(["example.com"], app_uid, [5300])
        out["tor_unresolved"] = way(SPLIT_IP)
        if app_uid:             # this whole process is "an app started outside Tor"
            peer.kill()
            print(json.dumps(out), flush=True)
            os._exit(0)
        query("cdn.example.com", "9.9.9.9")
        out["tor_split"] = way(SPLIT_IP)
        query("other.org", "9.9.9.9")
        out["tor_other"] = way(OTHER_IP)
        split.remove_table()
        out["tor_table_lost"] = way(SPLIT_IP)
        m.enter_entropy([], app_uid, [5300])
        out["tor_no_domains"] = way(SPLIT_IP)
        m.leave_entropy()
        out["back"] = m.status()["mode"]
        m.set_mullvad([])
        out["off"] = [m.status()["mode"], split._table_loaded(), os.path.exists(state)]
    peer.kill()
    print(json.dumps(out), flush=True)
    os._exit(0)


if __name__ == "__main__":
    internet() if "--internet" in sys.argv else main()
