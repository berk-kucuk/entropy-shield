"""4.7: world map, history, trusted networks, profiles, remote control."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import history, networks, profiles, remote, worldmap  # noqa: E402
from core import config  # noqa: E402


class WorldMapTests(unittest.TestCase):
    def test_land_of_a_window_matches_the_polygons(self):
        dots = worldmap.land_in(-10, 62, 50, 32, 1.5)
        self.assertTrue(dots)
        self.assertTrue(all(worldmap.is_land(*d) for d in dots))
        self.assertTrue(all(-10 <= lon <= 50 and 32 <= lat <= 62 for lon, lat in dots))
        # The same grid seen through a smaller window: the dots do not shift.
        inner = worldmap.land_in(0, 55, 30, 40, 1.5)
        self.assertEqual(set(inner), {d for d in dots if 0 < d[0] < 30 and 40 < d[1] < 55})

    def test_land_and_sea(self):
        self.assertTrue(worldmap.is_land(10, 50))       # Germany
        self.assertTrue(worldmap.is_land(-100, 40))     # USA
        self.assertFalse(worldmap.is_land(-30, 30))     # Atlantic
        self.assertFalse(worldmap.is_land(34, 43))      # Black Sea
        self.assertFalse(worldmap.is_land(-85, 59))     # Hudson Bay

    def test_iso6709(self):
        lat, lon = worldmap._iso6709("+4101+02858")
        self.assertAlmostEqual(lat, 41.0167, places=3)
        self.assertAlmostEqual(lon, 28.9667, places=3)
        lat, lon = worldmap._iso6709("-332831-0703906")
        self.assertLess(lat, 0)
        self.assertLess(lon, 0)
        self.assertIsNone(worldmap._iso6709("garbage"))

    def test_relay_place_needs_a_country_and_city(self):
        self.assertIsNone(worldmap.relay_place(""))
        self.assertIsNone(worldmap.relay_place("se"))


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_DATA_HOME": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_session_lifecycle(self):
        history.begin("mullvad", "Zurich, Switzerland", now=1000)
        history.update_where("Stockholm, Sweden")
        history.finish(now=1600)
        s = history.load()
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0].where, "Stockholm, Sweden")
        self.assertEqual(s[0].seconds, 600)
        self.assertEqual(history.total_seconds(s, since=1300), 300)
        history.clear()
        self.assertEqual(history.load(), [])

    def test_open_session_is_closed_by_the_next(self):
        history.begin("entropy", "Tor", now=10)
        history.begin("mullvad", "Oslo", now=20)
        s = history.load()
        self.assertEqual(s[0].end, 20)
        self.assertEqual(s[1].end, 0)

    def test_bad_records_are_dropped(self):
        p = Path(self.tmp.name) / "entropy-shield" / "history.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps([
            {"mode": "mullvad", "where": "ok", "start": 1, "end": 2},
            {"mode": "evil", "where": "x", "start": 1},
            {"mode": "entropy", "where": "x", "start": True},
            "nonsense",
        ]))
        self.assertEqual([s.where for s in history.load()], ["ok"])

    def test_file_is_private(self):
        history.begin("entropy", "Tor", now=1)
        p = Path(self.tmp.name) / "entropy-shield" / "history.json"
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)


class NetworkTests(unittest.TestCase):
    RAW = ("Wired connection 1:2ab6568a-741d-3f7d-858a-169fdc8345cb:802-3-ethernet\n"
           "lo:a67788cb-7f7d-4abf-897a-b16aba391490:loopback\n"
           "Caf\\:e:11111111-2222-3333-4444-555555555555:802-11-wireless\n"
           "wg0-mullvad:a32bd130-65e6-4bb9-82fc-fc51996b14df:wireguard\n"
           "bad:not-a-uuid:802-11-wireless\n")

    def test_parse_keeps_only_physical_networks(self):
        nets = networks.parse_active(self.RAW)
        self.assertEqual([n.name for n in nets], ["Wired connection 1", "Caf:e"])
        self.assertEqual([n.kind for n in nets], ["wired", "wifi"])

    def test_verdict(self):
        nets = networks.parse_active(self.RAW)
        self.assertEqual(networks.verdict([], []), "none")
        self.assertEqual(networks.verdict(nets, []), "untrusted")
        trusted = [{"uuid": n.uuid} for n in nets]
        self.assertEqual(networks.verdict(nets, trusted), "trusted")
        self.assertEqual(networks.verdict(nets, trusted[:1]), "untrusted")

    def test_config_validates_trusted_networks(self):
        merged = config._merge_validated(config._DEFAULTS, {"trusted_networks": {
            "networks": [{"uuid": "2ab6568a-741d-3f7d-858a-169fdc8345cb", "name": "Home\nx"},
                         {"uuid": "../../etc"}, "x"],
            "action": "rm -rf"}})
        tn = merged["trusted_networks"]
        self.assertEqual(len(tn["networks"]), 1)
        self.assertNotIn("\n", tn["networks"][0]["name"])
        self.assertEqual(tn["action"], "mullvad")


class ProfileTests(unittest.TestCase):
    def test_matching(self):
        p = profiles.get("maximum")
        self.assertEqual(profiles.matching("mullvad", {}, dict(p.mullvad)), "maximum")
        self.assertEqual(profiles.matching("mullvad", {}, {}), "")
        layers = dict(profiles.get("private").layers)
        self.assertEqual(profiles.matching("entropy", layers, {}), "private")
        layers["use_i2p"] = True
        self.assertEqual(profiles.matching("entropy", layers, {}), "")

    def test_profile_flags_are_known_to_the_backend(self):
        from core import mullvad
        for p in profiles.PROFILES:
            for k in p.mullvad:
                self.assertIn(k, mullvad._FLAGS)


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.env = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_commands_are_a_fixed_set(self):
        for ok in ("toggle", "connect", "disconnect", "show", "hide",
                   "profile:maximum", "location:se got"):
            self.assertTrue(remote.valid_command(ok), ok)
        for bad in ("", "rm", "profile:../x", "location:se;reboot", "toggle\nx",
                    "profile:" + "a" * 40):
            self.assertFalse(remote.valid_command(bad), bad)

    def test_state_round_trip_and_privacy(self):
        remote.write_state("connected", "mullvad", "Oslo", 100.0, "everyday",
                           {"protected": "Korunuyor"})
        d = remote.read_state()
        self.assertEqual(d["state"], "connected")
        self.assertEqual(d["strings"]["protected"], "Korunuyor")
        self.assertEqual(remote.runtime_dir().stat().st_mode & 0o777, 0o700)
        self.assertEqual(remote.state_path().stat().st_mode & 0o777, 0o600)

    def test_state_of_a_dead_process_is_ignored(self):
        remote.write_state("connected", "mullvad")
        data = json.loads(remote.state_path().read_text())
        data["pid"] = 2 ** 22 + 12345
        remote.state_path().write_text(json.dumps(data))
        self.assertEqual(remote.read_state(), {})


if __name__ == "__main__":
    unittest.main()
