"""The status card, the location list and what the panel widget reads."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_HOME = tempfile.mkdtemp()
os.environ.update(HOME=_HOME, XDG_CONFIG_HOME=_HOME + "/.config")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QPoint, Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

from core import mullvad, remote, worldmap  # noqa: E402
from core.config import cfg  # noqa: E402
from gui import location_list as ll  # noqa: E402
from gui.mullvad_panel import MullvadPanel  # noqa: E402
from gui.status_card import DustEmblem, StatusCard  # noqa: E402

WIDGET = ROOT / "plasmoid" / "org.mazelinux.entropyshield" / "contents"


def _relay(name, ip="192.0.2.1"):
    return mullvad.Relay(name, "Host", True, ip)


COUNTRIES = [
    mullvad.Country("Germany", "de", [mullvad.City("Frankfurt", "fra", [
        _relay("de-fra-wg-001"), _relay("de-fra-wg-002")])]),
    mullvad.Country("Sweden", "se", [
        mullvad.City("Gothenburg", "got", [_relay("se-got-wg-001")]),
        mullvad.City("Stockholm", "sto", [_relay("se-sto-wg-001")])]),
]


class EmblemTest(unittest.TestCase):
    def test_still_except_while_connecting_and_right_after_a_change(self):
        e = DustEmblem(88)
        e.show()
        QTest.qWait(80)
        self.assertFalse(e._timer.isActive())
        e.set_state("connecting")
        QTest.qWait(1600)
        self.assertTrue(e._timer.isActive())
        for state in ("on", "error", "off"):
            e.set_state(state)
            self.assertTrue(e._timer.isActive(), state)
            QTest.qWait(1600)
            self.assertFalse(e._timer.isActive(), state)
        e.set_state("connecting")
        e.hide()
        self.assertFalse(e._timer.isActive())

    def test_grains_stay_in_the_box(self):
        e = DustEmblem(88)
        for state in ("off", "connecting", "on", "error"):
            e.set_state(state)
            for x, y, a in e._positions():
                self.assertTrue(-12 < x < 112 and -12 < y < 112 and 0 <= a <= 1.0001, state)


class MapTest(unittest.TestCase):
    def test_places_are_inside_the_map(self):
        card = StatusCard()
        card.resize(528, 200)
        card.set_state("on")
        ist, box = (28.97, 41.02), card._map_rect()
        for exit_ in ((18.07, 59.33), (-118.2, 34.05), (151.2, -33.9), (139.7, 35.7),
                      (28.97, 41.02), (-70.6, -33.4)):
            card.set_places(ist, exit_, exit_name="x")
            for ll_ in (ist, exit_):
                at = card._at(ll_)
                self.assertTrue(box.contains(at), (exit_, at))
            card.grab()
        card.set_places(None, None)
        card.grab()

    def test_route_only_while_connected_or_connecting(self):
        card = StatusCard()
        card.set_places((29, 41), (18, 59))
        card.show()
        for state, moving in (("off", False), ("connecting", True), ("on", True),
                              ("error", False)):
            card.set_state(state)
            self.assertEqual(card._timer.isActive(), moving, state)
        card.hide()

    def test_distance(self):
        self.assertAlmostEqual(worldmap.distance_km((28.97, 41.02), (18.07, 59.33)), 2170, delta=40)


class LatencyTest(unittest.TestCase):
    def _ping(self, results):
        calls = []

        def run(argv, **_kw):
            calls.append(argv)
            return results[len(calls) - 1]
        with mock.patch.object(mullvad.shutil, "which", lambda n: "/usr/bin/" + n), \
                mock.patch.object(mullvad.subprocess, "run", run):
            return mullvad.ping("192.0.2.1"), calls

    def test_measured_beside_the_tunnel(self):
        ok = mock.Mock(returncode=0, stdout="rtt min/avg/max/mdev = 1.0/41.5/50.0/0.1 ms")
        ms, calls = self._ping([ok])
        self.assertEqual(ms, 41.5)
        self.assertEqual(calls[0][:2], ["/usr/bin/mullvad-exclude", "/usr/bin/ping"])

    def test_plain_ping_when_mullvad_exclude_fails(self):
        ok = mock.Mock(returncode=0, stdout="rtt min/avg/max/mdev = 1.0/9.0/9.0/0.1 ms")
        ms, calls = self._ping([mock.Mock(returncode=1, stdout=""), ok])
        self.assertEqual((ms, calls[1][0]), (9.0, "/usr/bin/ping"))

    def test_no_answer_is_not_asked_twice(self):
        ms, calls = self._ping([mock.Mock(returncode=1, stdout="1 packets transmitted, 0 received")])
        self.assertEqual((ms, len(calls)), (None, 1))

    def test_nearest_relays(self):
        at = {"de-fra-wg-001": (8.7, 50.1), "se-got-wg-001": (12, 57.7),
              "se-sto-wg-001": (18.1, 59.3)}
        with mock.patch.object(worldmap, "relay_place", at.get):
            got = mullvad.nearest_relays(COUNTRIES, (13.4, 52.5), 2)
        self.assertEqual([r.hostname for r in got], ["de-fra-wg-001", "se-got-wg-001"])
        self.assertEqual(len(mullvad.nearest_relays(COUNTRIES, None)), 2)


class LocationListTest(unittest.TestCase):
    def setUp(self):
        self.set = []
        self.pings = {"de-fra-wg-001": 40.0, "se-sto-wg-001": 70.0, "se-got-wg-001": 65.0}
        for name, fn in (
                ("set_location", lambda *a: self.set.append(a)),
                ("settings", lambda: mullvad.Settings(location="se sto")),
                ("status", lambda: mullvad.Status(state="disconnected")),
                ("ping_many", lambda rs, workers=16: {
                    r.hostname: self.pings[r.hostname] for r in rs if r.hostname in self.pings})):
            p = mock.patch.object(mullvad, name, fn)
            p.start()
            self.addCleanup(p.stop)
        cfg().set("mullvad_favorites", ["se sto"])
        cfg().set("mullvad_recent", ["se sto", "de fra"])
        self.p = MullvadPanel()
        self.p._relays = COUNTRIES
        self.p.resize(528, 700)
        self.p.show()
        self.p._show_list(True)
        self.p._on_settings(mullvad.settings())
        QTest.qWait(150)

    def tearDown(self):
        for _ in range(50):
            if not self.p._jobs.busy:
                break
            QTest.qWait(20)
        self.p.hide()

    def rows(self, role=Qt.ItemDataRole.DisplayRole):
        t = self.p._tree
        return [t.topLevelItem(i).data(0, role) for i in range(t.topLevelItemCount())
                if not t.topLevelItem(i).isHidden()]

    def click(self, name, zone="row", last=True):
        t = self.p._tree
        item = [i for i in self.p._items() if i.text(0) == name]
        item = max(item, key=lambda i: t.visualItemRect(i).top()) if last else item[0]
        t.scrollToItem(item)
        w = t.viewport().width()
        x = {"row": 80, "star": w - 45, "arrow": w - 15}[zone]
        QTest.mouseClick(t.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(x, t.visualItemRect(item).center().y()))
        QTest.qWait(120)

    def test_groups_and_latency(self):
        self.assertEqual(self.rows(), ["Fastest location", "FAVORITES", "Stockholm", "RECENT",
                                       "Frankfurt", "ALL COUNTRIES", "Germany", "Sweden"])
        self.assertEqual(self.rows(ll.MS)[2], 70.0)
        self.assertEqual(self.rows(ll.MS)[4], 40.0)
        self.assertTrue(self.rows(ll.CURRENT)[2])

    def test_star_arrow_and_row_do_different_things(self):
        self.click("Germany", "arrow")
        self.assertTrue(next(i for i in self.p._items() if i.text(0) == "Germany").isExpanded())
        self.assertEqual(self.set, [])
        self.click("Germany", "star")
        self.assertEqual(cfg().get("mullvad_favorites"), ["se sto", "de"])
        self.assertEqual(self.set, [])
        self.click("Germany")
        self.assertEqual(self.set, [("de", "", "")])
        self.assertEqual(cfg().get("mullvad_recent")[0], "de")

    def test_fastest_picks_the_lowest_latency(self):
        with mock.patch.object(worldmap, "relay_place", lambda h: (10, 50)):
            self.click("Fastest location")
            QTest.qWait(200)
        self.assertEqual(self.set, [("de", "fra", "")])
        self.assertFalse(self.p._measuring)

    def test_search_shows_countries_only_and_folds_back(self):
        self.p._search.setText("stock")
        self.assertEqual(self.rows(), ["Sweden"])
        self.p._search.setText("")
        self.assertEqual(len(self.rows()), 8)
        self.assertFalse(any(i.isExpanded() for i in self.p._items()))

    def test_no_pings_by_themselves_while_mullvad_is_disguised(self):
        self.p._pinged.clear()
        with mock.patch.object(self.p._jobs, "run") as run:
            self.p._settings.obfuscation = "shadowsocks"
            self.p._measure_shown()
            run.assert_not_called()
            self.p._settings.obfuscation = "auto"
            self.p._measure_shown()
            run.assert_called_once()

    def test_quick_locations_for_the_widget(self):
        self.p._status = mullvad.Status(state="connected", hostname="se-sto-wg-001")
        self.assertEqual(self.p.quick_locations(), [
            {"key": "se sto", "name": "Stockholm", "ms": 70, "current": True},
            {"key": "de fra", "name": "Frankfurt", "ms": 40, "current": False}])
        self.assertTrue(all(remote.valid_command("location:" + q["key"])
                            for q in self.p.quick_locations()))


class WidgetTextsTest(unittest.TestCase):
    def setUp(self):
        from PyQt6.QtQml import QJSEngine
        self.js = QJSEngine()
        src = (WIDGET / "ui" / "strings.js").read_text(encoding="utf-8")
        r = self.js.evaluate(src.replace(".pragma library", "", 1))
        self.assertFalse(r.isError(), r.toString())

    def tr(self, text, locale):
        return self.js.evaluate(f"tr({json.dumps(text)}, {json.dumps(locale)})").toString()

    def test_every_language_and_every_text(self):
        from gui import i18n
        page = (WIDGET / "ui" / "configGeneral.qml").read_text(encoding="utf-8")
        used = set(re.findall(r'loc\("([^"]+)"\)', page)) | {"Appearance"}
        self.assertEqual(used, set(self.js.evaluate("en").toVariant()))
        for code, _name in i18n.LANGUAGES:
            if code != "en":
                rows = self.js.evaluate(f"table[{json.dumps(code)}]").toVariant()
                self.assertEqual(len(rows), len(used), code)

    def test_locales(self):
        self.assertEqual(self.tr("Ring", "tr_TR"), "Halka")
        self.assertEqual(self.tr("Ring", "zh_HK"), self.tr("Ring", "zh_TW"))
        self.assertEqual(self.tr("Traffic", "pt_PT"), "Tráfego")
        self.assertEqual(self.tr("Ring", "en_GB"), "Ring")
        self.assertEqual(self.tr("Ring", "sv_SE"), "Ring")


if __name__ == "__main__":
    unittest.main()
