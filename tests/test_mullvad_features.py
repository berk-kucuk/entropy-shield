"""Tests for the 4.5.0 Mullvad additions: relay IPs and favourites, the
Mullvad-mode leak verdicts and the new config keys."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import mullvad  # noqa: E402
from core import mullvad_leak as leak  # noqa: E402
from core import config  # noqa: E402

RELAYS = (
    "Sweden (se)\n"
    "\tGothenburg (got) @ 57.70887°N, 11.97456°W\n"
    "\t\tse-got-wg-001 (185.213.154.66, 2a03:1b20:5:f011::a01f) - hosted by 31173 (Mullvad-owned)\n"
)


class RelayAndFavouriteTest(unittest.TestCase):
    def test_relay_ip_is_parsed(self):
        r = mullvad.parse_relays(RELAYS)[0].cities[0].relays[0]
        self.assertEqual((r.hostname, r.provider, r.owned, r.ipv4),
                         ("se-got-wg-001", "31173", True, "185.213.154.66"))

    def test_location_keys(self):
        for good in ("se", "se got", "se-got-wg-001"):
            self.assertTrue(mullvad.valid_location_key(good), good)
        for bad in ("", "se got x", "-rf", "se;id", "SE", 5, None, "se  got"):
            self.assertFalse(mullvad.valid_location_key(bad), bad)
        self.assertEqual(mullvad.location_parts("se got"), ("se", "got", ""))
        self.assertEqual(mullvad.location_parts("se-got-wg-001"), ("", "", "se-got-wg-001"))

    def test_ping_refuses_non_addresses(self):
        self.assertIsNone(mullvad.ping("-c 9 example.org"))


class LeakVerdictTest(unittest.TestCase):
    def test_exit(self):
        self.assertTrue(leak.check_exit({"ip": "1.2.3.4", "mullvad_exit_ip": True}).passed)
        self.assertFalse(leak.check_exit({"ip": "1.2.3.4", "mullvad_exit_ip": False}).passed)
        self.assertFalse(leak.check_exit(None).passed)

    def test_ipv6(self):
        self.assertTrue(leak.check_ipv6(None, False).passed)            # blocked
        self.assertTrue(leak.check_ipv6({"mullvad_exit_ip": True}, True).passed)
        self.assertFalse(leak.check_ipv6({"ip": "2001:db8::1", "mullvad_exit_ip": False},
                                         False).passed)

    def test_dns(self):
        ok = [{"mullvad_dns": True, "mullvad_dns_hostname": "se-got-wg-001"}]
        leaked = [{"mullvad_dns": False, "organization": "My ISP"}]
        self.assertTrue(leak.check_dns(ok, False).passed)
        self.assertFalse(leak.check_dns(leaked, False).passed)
        self.assertTrue(leak.check_dns(leaked, True).passed)            # the user's own DNS
        self.assertFalse(leak.check_dns(None, False).passed)

    def test_udp_route(self):
        self.assertTrue(leak.check_udp_route("wg0-mullvad").passed)
        self.assertFalse(leak.check_udp_route("enp42s0").passed)
        self.assertFalse(leak.check_udp_route("").passed)


class ConfigTest(unittest.TestCase):
    def test_favourites_are_filtered(self):
        self.assertEqual(config._favorites(["se", "se got", "x;y", "se", 3]), ["se", "se got"])

    def test_desktop_files_are_filtered(self):
        self.assertEqual(
            config._desktop_files(["/usr/share/applications/firefox.desktop",
                                   "relative.desktop", "/etc/passwd",
                                   "/a\nb.desktop"]),
            ["/usr/share/applications/firefox.desktop"])


if __name__ == "__main__":
    unittest.main()
