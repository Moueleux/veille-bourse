import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import actualites
import alertes
import analyze
import analyzer
import etat
import notifications
from db import get_connection, init_db

NOW = datetime(2026, 12, 28, 7, 51, tzinfo=timezone.utc)
CUBA = [("a.com", "Trump says US launched strike against Cuba"), ("b.com", "Explosions reported in Havana, military strike on shipyard"),
        ("c.com", "US carries out precision strike against Cuba shipyard"), ("d.com", "US military launched strike against Cuba shipyard, Trump says")]


def empty():
    return {"debut": (NOW - timedelta(days=5)).isoformat(), "recents": [], "habitude": {}, "alertes": []}


def rows(pairs, now=NOW, age=10):
    return [(now - timedelta(minutes=age), site, title) for site, title in pairs]


class Alertes(unittest.TestCase):
    def test_only_facts_are_grave(self):
        for title, place in (("Trump says US launched strike against Cuba", "Cuba"), ("Magnitude 7.2 quake shakes Japan", "Japon"),
                             ("Iran-backed Houthi rebels say airstrike in Yemen kills two", "Yémen"), ("Pakistan air strikes kill 12 in Afghanistan", "Afghanistan"), ("Finland says Russian missile violated its airspace", "Finlande"), ("Suicide bomber kills 27 at a funeral in Pakistan", "Pakistan"), ("Earthquake in China kills at least 61 as rescuers search", "Chine"), ("President of Kenya shot dead in Nairobi", "Kenya")):
            self.assertEqual((alertes.gravity(title) or ("", ""))[1], place, title)
        for title in ("Lawmakers warn Trump against military strike on Cuba", "Trump could launch airstrikes on Iran", "Volkswagen workers launch strike in Germany",
                      "Why the US military attack on Cuba matters", "Remembering the 1941 attack on US forces", "Magnitude 5.2 quake shakes Japan", "Plane crash kills four in Nigeria", "Former Canadian prime minister Paul Martin dies at 88",
                      "Lightning strikes kill two in India", "Film review: air strike over Iraq"):
            self.assertIsNone(alertes.gravity(title), title)

    def test_one_alert_per_event(self):
        state = empty()
        self.assertEqual([a["lieu"] for a in alertes.update(state, rows(CUBA), NOW)], ["Cuba"])
        for hours in range(1, 90):
            now = NOW + timedelta(hours=hours)
            self.assertEqual(alertes.update(state, rows([(f"s{hours}{k}{s}", t) for k in range(4) for s, t in CUBA], now), now), [])
        later = now + timedelta(days=4)  # plus rien pendant quatre jours : nouvel événement
        self.assertEqual(len(alertes.update(state, rows(CUBA, later), later)), 1)

    def test_an_event_between_two_countries_gives_one_alert(self):
        titles = ["Pakistani airstrikes in Afghanistan kill 12, Taliban says", "Pakistan airstrikes kill 12 people, Afghan officials say",
                  "Children among 12 killed in Pakistan airstrikes in Afghanistan", "Afghan homes: Pakistani airstrikes kill 12 women and children"]
        state = empty()
        got = [a for m in (0, 15, 30, 120) for a in alertes.update(state, rows([(f"{m}{i}", t) for i, t in enumerate(titles)], NOW + timedelta(minutes=m)), NOW + timedelta(minutes=m))]
        self.assertEqual(len(got), 1)

    def test_several_sites_and_wordings_are_needed(self):
        same = [(f"s{i}.com", CUBA[0][1]) for i in range(20)]
        for pairs in (CUBA[:3], same, [("a.com", t) for _, t in CUBA]):
            self.assertEqual(alertes.update(empty(), rows(pairs), NOW), [])
        self.assertEqual(alertes.update(empty(), rows(CUBA, age=600), NOW), [])  # vieux articles

    def test_ongoing_war_stays_silent_and_start_is_silent(self):
        state = empty()
        for i in range(190, 0, -1):
            alertes.update(state, rows([(f"o{i}{k}", f"Airstrike hits Cuba port number {i} {k}") for k in range(3)], NOW - timedelta(minutes=15 * i)), NOW - timedelta(minutes=15 * i))
        state["alertes"] = []
        self.assertEqual(alertes.update(state, rows(CUBA), NOW), [])
        self.assertEqual(alertes.update({**empty(), "debut": None}, rows(CUBA), NOW), [])

    def test_sent_once_without_bet_or_headline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, sent = Path(tmp) / "data/alertes.json", Path(tmp) / "envoyees.json"
            alertes.save(empty(), path)
            alertes.record(rows(CUBA), NOW, path)
            real = alertes.to_send
            with mock.patch.object(alertes, "to_send", side_effect=lambda since: real(since, path)), mock.patch.object(notifications.lanceur, "query", return_value=[]), \
                    mock.patch.object(notifications, "send") as send:
                self.assertEqual([notifications.notify_new(NOW + timedelta(minutes=m), sent) for m in (0, 5, 30)], [(1, 0), (0, 0), (0, 0)])
            text = " ".join(send.call_args.args[:2])
            self.assertIn("Cuba", text)
            self.assertIn("aucun pari", text)
            self.assertFalse(any(t in text for _, t in CUBA))
        self.assertIn("data/alertes.json", etat.FILES)

    def test_night_alerts_wait_for_the_morning(self):
        utc = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=timezone.utc)  # Paris : une heure de plus
        alert = {"lieu": "Cuba", "lieux": ["Cuba"], "type": "attentat", "sites": 4, "exemples": ["a.com"], "utc": utc(28, 0, 6).isoformat()}
        with tempfile.TemporaryDirectory() as tmp:
            sent = Path(tmp) / "envoyees.json"
            to_send = lambda since: [alert] if datetime.fromisoformat(alert["utc"]) >= since else []
            with mock.patch.object(alertes, "to_send", side_effect=to_send), mock.patch.object(notifications.lanceur, "query", return_value=[]), \
                    mock.patch.object(notifications, "send") as send:
                got = [notifications.notify_new(t, sent)[0] for t in (utc(28, 0, 7), utc(28, 5, 59), utc(28, 6, 1), utc(28, 6, 6), utc(28, 12))]
            self.assertEqual(got, [0, 0, 1, 0, 0])
            self.assertIn("28/12 à 01 h 06", send.call_args.args[1])
        self.assertIsNone(notifications.info_since(utc(28, 22, 0)))
        self.assertIsNotNone(notifications.info_since(utc(28, 21, 59)))

    def test_titles_of_a_press_file(self):
        line = "\t".join(["x"] * 3 + ["site.com", "https://site.com/a"] + ["x"] * 21 + ["<PAGE_PRECISEPUBTIMESTAMP>20261228074500</PAGE_PRECISEPUBTIMESTAMP><PAGE_TITLE>US &amp;amp; Cuba</PAGE_TITLE>"])
        self.assertEqual(actualites.gdelt_titles(line + "\nbad"), [(datetime(2026, 12, 28, 7, 45, tzinfo=timezone.utc), "site.com", "US & Cuba")])

    def test_grave_event_is_analysed_first_and_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = get_connection(Path(tmp) / "t.db")
            init_db(conn)
            news = lambda title, mins, site: {"title": title, "url": f"https://{site}/x", "domain": site, "official": False, "theme": "guerre", "summary": None,
                                              "origin": "gdelt", "published": NOW - timedelta(minutes=mins)}
            actualites.store_news(conn, [news("Sheikh Hasina vows return despite death sentence", 5, "h.com"), news("Oil sanctions signed by president", 6, "o.com"),
                                         news(CUBA[0][1], 29, "a.com"), news("Explosions reported in Havana port", 20, "b.com")], NOW)
            found, _ = analyzer.prefilter_announcements(conn, now_utc=NOW, excluded_uids=set(), max_candidates=15, include_stale_published=False)
            self.assertIn("Cuba", found[0]["grave"])
            self.assertEqual(sum(bool(c.get("grave")) for c in found), 1)
            item = lambda grave: dict(event_uid="1", source_kind="imprevue", mode="étude", event_type="guerre", **({"grave": "x"} if grave else {}))
            with mock.patch.object(analyze, "is_market_open", return_value=(True, "")), mock.patch.object(analyze, "remaining_analyses", return_value=200):
                pick = lambda c: len(analyze.choose(conn, c, 20, NOW))
                self.assertEqual((pick([item(False)] * 9), pick([item(True)] * 9)), (3, 6))
            with mock.patch.object(analyze, "is_market_open", return_value=(True, "")), mock.patch.object(analyze, "remaining_analyses", return_value=30):
                self.assertEqual(len(analyze.choose(conn, [item(True)] * 9, 20, NOW)), 0)  # la réserve du jour reste protégée
            conn.close()


if __name__ == "__main__":
    unittest.main()
