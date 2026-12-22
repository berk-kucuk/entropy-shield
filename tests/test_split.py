"""Domain split tunneling: names, DNS replies, the ruleset, and the whole
thing for real in an unprivileged network namespace."""
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import config, direct, firewall, split  # noqa: E402
from core.torify.launcher import LaunchError  # noqa: E402


class DomainTest(unittest.TestCase):
    def test_what_people_paste_becomes_a_domain(self):
        for raw, want in (("example.com", "example.com"),
                          (" https://user@www.Example.com:8443/a?b#c ", "www.example.com"),
                          ("*.example.com", "example.com"), ("example.com.", "example.com"),
                          ("bücher.de", "xn--bcher-kva.de")):
            self.assertEqual(split.clean_domain(raw), want)

    def test_everything_else_is_refused(self):
        for raw in ("", "localhost", "com", "1.2.3.4", "[::1]", "a..b", "-a.com", "x.onion",
                    "a.com;reboot", 'a.com"', "a.com\nb", "a" * 64 + ".com", None, 5,
                    "$(id).com", "a'b.com"):
            got = split.clean_domain(raw)
            self.assertTrue(got is None or got == "a.com", (raw, got))

    def test_subdomains_are_covered_by_their_parent(self):
        self.assertEqual(split.clean_domains(
            ["cdn.example.com", "example.com", "example.com", "example.org", 3]),
            ["example.com", "example.org"])
        d = {"example.com"}
        self.assertEqual(split.match("a.b.EXAMPLE.com.", d), "example.com")
        self.assertIsNone(split.match("notexample.com", d))
        self.assertIsNone(split.match("example.com.evil.net", d))

    def test_config_filters_the_lists(self):
        merged = config._merge_validated(config._DEFAULTS, {"split_tunnel": {
            "mullvad_domains": ["https://a.example/", "x y;", 1], "entropy_domains": "no"}})
        self.assertEqual(merged["split_tunnel"],
                         {"mullvad_domains": ["a.example"], "entropy_domains": []})

    def test_only_public_addresses(self):
        for bad in ("127.0.0.1", "192.168.1.1", "10.64.0.1", "10.192.0.5", "100.64.0.1",
                    "224.0.0.1", "0.0.0.0", "::1", "fe80::1", "fc00::1", "x"):
            self.assertFalse(split.usable(bad), bad)
        self.assertTrue(split.usable("93.184.216.34"))


class ReplyTest(unittest.TestCase):
    @staticmethod
    def _reply(flags=0x8180):
        q = b"\3www\7example\3com\0"
        return (struct.pack("!6H", 1, flags, 1, 2, 0, 0) + q + struct.pack("!HH", 1, 1)
                + b"\xc0\x0c" + struct.pack("!HHIH", 5, 1, 60, 6) + b"\3cdn\xc0\x10"
                + b"\xc0\x2d" + struct.pack("!HHIH", 1, 1, 30, 4) + bytes([93, 184, 216, 34]))

    def test_addresses_behind_a_cname(self):
        self.assertEqual(split.parse_reply(self._reply()),
                         ("www.example.com", [("93.184.216.34", 30)]))

    def test_queries_errors_and_garbage(self):
        self.assertIsNone(split.parse_reply(self._reply(0x0100)))
        self.assertIsNone(split.parse_reply(self._reply(0x8183)))
        whole = self._reply()
        for n in range(len(whole)):
            self.assertIsNone(split.parse_reply(whole[:n]))
        loop = struct.pack("!6H", 1, 0x8180, 1, 1, 0, 0) + b"\xc0\x0c" + b"\0" * 20
        self.assertIsNone(split.parse_reply(loop))
        for n in range(48):
            split.udp_payload(b"\x45" + b"\0" * n)


class CacheTest(unittest.TestCase):
    def test_subdomains_and_aliases_from_resolved(self):
        def e(name, kind, /, **rr):
            return {"key": {"name": name, "type": kind, "class": 1},
                    "rrs": [{"rr": {"key": {"name": name, "type": kind}, **rr}}]}
        raw = json.dumps([{"protocol": "dns", "cache": [
            e("img.example.com", 5, name="x.cdn.net"),
            e("x.cdn.net", 1, address=[93, 184, 216, 34]),
            e("example.com", 1, address=[151, 101, 1, 140]),
            e("other.org", 1, address=[1, 1, 1, 1]),
            e("bad.example.com", 1, address="x"), e("loop.example.com", 5, name="loop.example.com"),
        ]}, {"protocol": "dns"}, 7])
        got = {n: [a for a, _t in x] for n, x in split.cached_answers({"example.com"}, raw)}
        self.assertEqual(got, {"img.example.com": ["93.184.216.34"],
                               "example.com": ["151.101.1.140"]})
        self.assertEqual(split.cached_answers({"example.com"}, "not json"), [])


class RulesTest(unittest.TestCase):
    def test_tor_rules_only_spare_marked_connections(self):
        mark = f"ct mark 0x{split.DIRECT_CT_MARK:08x} return"
        self.assertEqual(firewall._nft_build(True, False, 9040, 5300, 5380, "43").count(mark), 3)
        self.assertNotIn(mark, firewall._nft_build(False, False, 9040, 5300, 5380, None,
                                                   use_i2p=True))

    def test_mullvad_and_tor_marks_never_mix(self):
        mv = split.build_rules("mullvad", ["93.184.216.34"], [53], True)
        tor = split.build_rules("entropy", ["93.184.216.34"], [53, 5300], True, 1000)
        self.assertIn("0x6d6f6c65", mv)
        self.assertNotIn("cgroup", mv)
        self.assertNotIn("0x6d6f6c65", tor)
        self.assertIn('level 4 "user.slice/user-1000.slice/user@1000.service/', tor)


class DirectAppTest(unittest.TestCase):
    def test_app_is_kept_off_the_system_proxy(self):
        argv, env = direct.prepare(["/usr/bin/chromium", "x"],
                                   {"ALL_PROXY": "socks5h://127.0.0.1:9050", "HOME": "/h"})
        self.assertEqual(argv, ["/usr/bin/chromium", "--no-proxy-server", "x"])
        self.assertNotIn("ALL_PROXY", env)
        self.assertEqual(env["HOME"], "/h")

    def test_flatpak_is_refused(self):
        with self.assertRaises(LaunchError):
            direct.prepare(["/usr/bin/flatpak", "run", "org.x.Y"], {})


class NamespaceTest(unittest.TestCase):
    def test_end_to_end(self):
        probe = subprocess.run(["unshare", "-Urn", "nft", "list", "tables"],
                               capture_output=True)
        if probe.returncode != 0:
            self.skipTest("no unprivileged network namespaces here")
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run(["unshare", "-Urn", sys.executable,
                                str(ROOT / "tests" / "split_netns.py")],
                               env=dict(os.environ, SPLIT_TMP=tmp),
                               capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(got, {
            "before": "tun", "error": "", "unresolved": "tun", "reply": "93.184.216.34",
            "mullvad_split": "up", "mullvad_other": "tun", "counts": {"example.com": 1},
            "mode": "0o600", "after_flush": "up", "saved": ["example.com"],
            "kept_before": "tun", "kept_added": ["closed", "up", "tun"],
            "kept_removed": ["closed", "tun", "tun"],
            "tor_unresolved": "tor", "tor_split": "up", "tor_other": "tor",
            "tor_table_lost": "tor", "tor_no_domains": "tor", "back": "mullvad",
            "off": ["", False, False]})


if __name__ == "__main__":
    unittest.main()
