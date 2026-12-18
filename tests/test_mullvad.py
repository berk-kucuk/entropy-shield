"""core/mullvad.py: parsing the Mullvad CLI, validating what is sent to it."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import mullvad  # noqa: E402

_RELAYS = """Albania (al)
\tTirana (tia) @ 41.32795°N, 19.81902°W
\t\tal-tia-wg-001 (45.142.26.2, 2a04:27c0:0:e::f001) - hosted by iRegister (rented)

Sweden (se)
\tGothenburg (got) @ 57.70887°N, 11.97456°W
\t\tse-got-wg-001 (185.213.154.66, 2a03:1b20:5:f011::a01f) - hosted by 31173 (Mullvad-owned)
\tStockholm (sto) @ 59.32938°N, 18.06871°W
\t\tse-sto-wg-001 (185.65.135.66, 2a03:1b20:4:f011::a01f) - hosted by 31173 (Mullvad-owned)
"""


def _done(stdout: str = "", rc: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


class ParseTest(unittest.TestCase):
    def test_status_disconnected(self):
        st = mullvad.parse_status(json.dumps({
            "state": "disconnected",
            "details": {"location": {"country": "Sweden", "city": "Malmö",
                                     "ipv4": "203.0.113.9"}, "locked_down": False}}))
        self.assertEqual((st.state, st.locked_down, st.country, st.ip),
                         ("disconnected", False, "Sweden", "203.0.113.9"))
        self.assertFalse(st.tunnel_up)

    def test_status_connected_and_locked(self):
        st = mullvad.parse_status(json.dumps({"state": "connected", "details": {
            "location": {"country": "Sweden", "hostname": "se-got-wg-001"}}}))
        self.assertTrue(st.tunnel_up)
        st = mullvad.parse_status(json.dumps(
            {"state": "disconnected", "details": {"locked_down": True}}))
        self.assertTrue(st.locked_down)

    def test_status_garbage(self):
        self.assertEqual(mullvad.parse_status("not json").state, "error")
        self.assertEqual(mullvad.parse_status("[]").state, "error")

    def test_account(self):
        acc = mullvad.parse_account("Mullvad account:    1234123412341234\n"
                                    "Expires at:         2027-01-07 22:30:04 +03:00\n"
                                    "Device name:        Exotic Puma\n")
        self.assertTrue(acc.logged_in)
        self.assertEqual(acc.expiry.split(" ")[0], "2027-01-07")
        self.assertFalse(mullvad.parse_account("Not logged in on any account\n").logged_in)

    def test_relays(self):
        rel = mullvad.parse_relays(_RELAYS)
        self.assertEqual([c.code for c in rel], ["al", "se"])
        self.assertEqual([(c.name, c.code) for c in rel[1].cities],
                         [("Gothenburg", "got"), ("Stockholm", "sto")])
        r = rel[1].cities[0].relays[0]
        self.assertEqual((r.hostname, r.provider, r.owned), ("se-got-wg-001", "31173", True))
        self.assertFalse(rel[0].cities[0].relays[0].owned)
        self.assertEqual(mullvad.providers(rel), ["31173", "iRegister"])

    def test_settings_file(self):
        d = {
            "relay_settings": {"normal": {
                "location": {"only": {"custom_list": {"list_id": "L1"}}},
                "providers": {"only": {"providers": ["31173"]}},
                "ownership": {"only": "MullvadOwned"},
                "wireguard_constraints": {
                    "ip_version": {"only": "V4"}, "use_multihop": True,
                    "entry_location": {"only": {"location": {"city": ["se", "got"]}}}}}},
            "obfuscation_settings": {"selected_obfuscation": "udp2tcp"},
            "custom_lists": {"custom_lists": [{"id": "L1", "name": "Daily",
                                               "locations": [{"country": "se"},
                                                             {"country": "de", "city": "ber"}]}]},
            "allow_lan": False, "lockdown_mode": True, "auto_connect": True,
            "tunnel_options": {
                "wireguard": {"mtu": 1380, "quantum_resistant": "on",
                              "daita": {"enabled": True, "use_multihop_if_necessary": False}},
                "generic": {"enable_ipv6": False},
                "dns_options": {"state": "custom",
                                "default_options": {"block_ads": True},
                                "custom_options": {"addresses": ["9.9.9.9"]}}},
            "show_beta_releases": True,
        }
        st = mullvad.parse_settings(d)
        self.assertEqual((st.location, st.entry, st.multihop), ("Daily", "se got", True))
        self.assertEqual((st.ownership, st.providers, st.ip_version, st.obfuscation),
                         ("owned", ["31173"], "ipv4", "udp2tcp"))
        self.assertEqual((st.allow_lan, st.lockdown, st.auto_connect, st.ipv6, st.quantum),
                         (False, True, True, False, True))
        self.assertEqual((st.daita, st.daita_direct_only, st.mtu, st.beta), (True, True, 1380, True))
        self.assertEqual((st.custom_dns, st.dns_servers), (True, ["9.9.9.9"]))
        self.assertTrue(st.blockers["ads"])
        self.assertFalse(st.blockers["malware"])
        self.assertEqual(st.custom_lists[0].locations, ["se", "de ber"])
        # An unreadable or foreign file gives "unknown", not a crash.
        self.assertIsNone(mullvad.parse_settings({}).lockdown)
        self.assertIsNone(mullvad.parse_settings([]).lockdown)


class CommandTest(unittest.TestCase):
    def setUp(self):
        mock.patch.object(mullvad, "available", return_value=True).start()
        self.run = mock.patch.object(mullvad.subprocess, "run",
                                     return_value=_done()).start()
        self.addCleanup(mock.patch.stopall)

    def test_login_sends_number_on_stdin_only(self):
        mullvad.login("1234 1234 1234 1234")
        argv = self.run.call_args.args[0]
        self.assertEqual(argv, ["mullvad", "account", "login"])
        self.assertEqual(self.run.call_args.kwargs["input"], "1234123412341234\n")

    def test_login_rejects_bad_numbers(self):
        for bad in ("123", "abcd1234abcd1234", "1234123412341234 --help"):
            with self.assertRaises(mullvad.MullvadError):
                mullvad.login(bad)
        self.run.assert_not_called()

    def test_location_is_validated(self):
        mullvad.set_location("se", "got")
        self.assertEqual(self.run.call_args.args[0],
                         ["mullvad", "relay", "set", "location", "se", "got"])
        for args in (("--help",), ("se", "got; rm"), ("SE",), ("",)):
            with self.assertRaises(mullvad.MullvadError):
                mullvad.set_location(*args)

    def test_cli_error_is_reported(self):
        self.run.return_value = _done(rc=1, stderr="Error: daemon unreachable\n")
        with self.assertRaisesRegex(mullvad.MullvadError, "daemon unreachable"):
            mullvad.disconnect()

    def test_connect_leaves_lockdown_alone(self):
        mullvad.connect()
        calls = [c.args[0][1:] for c in self.run.call_args_list]
        self.assertEqual(calls, [["connect"]])

    def test_restore_turns_saved_protections_back_on(self):
        mullvad.restore({"lockdown": True, "auto_connect": False})
        calls = [c.args[0][1:] for c in self.run.call_args_list]
        self.assertEqual(calls, [["lockdown-mode", "set", "on"]])

    def test_release_turns_everything_off(self):
        states = iter(['{"state":"connected","details":{}}',
                       '{"state":"disconnected","details":{"locked_down":false}}'])

        def fake(argv, **_kw):
            if argv[1] == "status":
                return _done(next(states))
            return _done()
        self.run.side_effect = fake
        with mock.patch.object(mullvad, "settings",
                               return_value=mullvad.Settings(lockdown=True, auto_connect=False)):
            saved = mullvad.release()
        sent = [c.args[0][1:] for c in self.run.call_args_list if c.args[0][1] != "status"]
        self.assertEqual(sent, [["disconnect"], ["lockdown-mode", "set", "off"],
                                ["auto-connect", "set", "off"]])
        # What was on is handed back, so Mullvad mode can switch it on again.
        self.assertEqual(saved, {"lockdown": True, "auto_connect": False})

    def test_release_fails_if_mullvad_keeps_the_network(self):
        def fake(argv, **_kw):
            if argv[1] == "status":
                return _done('{"state":"disconnected","details":{"locked_down":true}}')
            return _done()
        self.run.side_effect = fake
        with mock.patch.object(mullvad.time, "sleep"):
            with self.assertRaises(mullvad.MullvadError):
                mullvad.release()

    def test_settings_commands(self):
        mullvad.set_flag("allow_lan", False)
        mullvad.set_flag("daita", True)
        mullvad.set_dns_blockers({"ads": True, "adult_content": True, "malware": False})
        mullvad.set_custom_dns(["9.9.9.9", " 2620:fe::fe "])
        mullvad.set_obfuscation("shadowsocks")
        mullvad.set_mtu(None)
        mullvad.set_providers([], ["31173"])
        mullvad.set_entry_location("se", "got")
        mullvad.set_location("", "", "se-got-wg-001")
        sent = [c.args[0][1:] for c in self.run.call_args_list]
        self.assertEqual(sent, [
            ["lan", "set", "block"], ["tunnel", "set", "daita", "on"],
            ["dns", "set", "default", "--block-ads", "--block-adult-content"],
            ["dns", "set", "custom", "9.9.9.9", "2620:fe::fe"],
            ["anti-censorship", "set", "mode", "shadowsocks"],
            ["tunnel", "set", "mtu", "any"], ["relay", "set", "provider", "any"],
            ["relay", "set", "entry", "location", "se", "got"],
            ["relay", "set", "location", "se-got-wg-001"]])

    def test_settings_values_are_validated(self):
        bad = (
            lambda: mullvad.set_flag("rm -rf", True),
            lambda: mullvad.set_custom_dns(["9.9.9.9; reboot"]),
            lambda: mullvad.set_custom_dns([]),
            lambda: mullvad.set_obfuscation("--help"),
            lambda: mullvad.set_ip_version("v5"),
            lambda: mullvad.set_mtu(9000),
            lambda: mullvad.set_ownership("mine"),
            lambda: mullvad.set_providers(["--all"], ["31173"]),
            lambda: mullvad.set_custom_list("x", ["Daily"]),
            lambda: mullvad.revoke_device("--account", ["Exotic Puma"]),
            lambda: mullvad.redeem("short"),
            lambda: mullvad.set_entry_location("se", "got", "--x"),
        )
        for fn in bad:
            with self.assertRaises(mullvad.MullvadError):
                fn()
        self.run.assert_not_called()

    def test_devices_and_split_tunnel(self):
        self.run.return_value = _done("Devices on the account:\nFast Lynx\nExotic Puma\n")
        self.assertEqual(mullvad.devices(), ["Fast Lynx", "Exotic Puma"])
        self.run.return_value = _done("Excluded PIDs:\n  4242\n  17\n")
        self.assertEqual(mullvad.excluded_pids(), [4242, 17])

    def test_daemon_down_is_not_active(self):
        self.run.return_value = _done(rc=1, stderr="Error: Management interface error\n")
        self.assertEqual(mullvad.status().state, "unavailable")
        self.assertFalse(mullvad.is_active())


if __name__ == "__main__":
    unittest.main()
