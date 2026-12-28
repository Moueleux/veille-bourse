"""Tests hors ligne des règles de prévision. Lancer : .venv/bin/python -m unittest -v"""
import csv
import io
import zipfile
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from rich.console import Console

import pandas as pd

import actions
import actualites
import analyze
import analyzer
import collect
import collectors
import essai_annonce
import forecast_verify
import etat
import lanceur
import limites
import notifications
import passage_github
import retards
import suivi
import systeme
import verification
from analyzer import SignalVerdict, count_votes, prefilter_announcements, public_text
from db import get_connection, init_db, insert_signal, upsert_calendar_events
from forecast_verify import scale_smt_to_biquote
from market_math import compute_trade_levels, entry_overshoot_atr, price_before_announcement
from releases import delay_stats, resolve_releases

NOW = datetime.now(timezone.utc).replace(microsecond=0)
SNAP = dict(price=100.0, currency="USD", quote_time_utc="", quote_time_paris="", quote_age_minutes=1, max_age_minutes=15,
            is_fresh=True, market_open=True, market_reason="", atr_daily=4.0, atr_pct=4.0, volatility_score=5,
            volatility_percentile=50.0, price_before=100.0, price_before_time=NOW - timedelta(minutes=5),
            quote_after_announcement=True)


def smt(title, forecast="", previous="", actual="", mins=5):
    t = (NOW - timedelta(minutes=mins)).isoformat()
    return dict(id=title, time=t, currency="USD", impact="high", title=title, forecast=forecast, previous=previous, actual=actual)


def bq(name, forecast, multiplier="none", mins=5, **extra):
    t = (NOW - timedelta(minutes=mins)).isoformat()
    return dict(time=t, currency="USD", name=name, forecast=forecast, multiplier=multiplier, **extra)


class Rules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "t.db"
        for target, name, value in ((limites, "STATE_PATH", "l.json"), (limites, "DATA_DIR", ""),
                                    (forecast_verify, "SMT_CACHE_PATH", "smt.json"), (actions, "CACHE", "a.json"), (lanceur, "DB_PATH", "t.db"),
                                    (lanceur, "STATE_PATH", "lanceur.json"), (lanceur, "HISTORY", "signaux.csv")):
            p = patch.object(target, name, Path(self.tmp.name) / value)
            p.start()
            self.addCleanup(p.stop)
        spacing = patch.dict(limites.MIN_SPACING_SECONDS, {"gemini": 0, "groq": 0, "gptoss": 0})
        spacing.start()
        self.addCleanup(spacing.stop)
        # Most tests are about what follows: here every source has already proved its speed.
        self.fast = patch.object(retards, "state", return_value={"mesures": 10, "mediane": 5.0, "etat": retards.ALLOWED})
        self.fast.start()
        self.addCleanup(patch.stopall)
        self.conn = get_connection(self.path)
        self.addCleanup(self.conn.close)
        init_db(self.conn)

    def poll(self, events, bq_events=(), at=NOW, smt_err=None, bq_err=()):
        with patch.object(collectors, "fetch_showmytrades_events", return_value=(events, smt_err)), \
             patch.object(collectors, "fetch_biquote_events", return_value=(list(bq_events), list(bq_err))):
            cal = collectors.collect_calendar()
        rows = resolve_releases(self.conn, cal["rows"], cal["bq_events"], at, cal["smt_ok"], cal["bq_ok"])
        upsert_calendar_events(self.conn, rows)
        return {r["name"]: dict(r) for r in self.conn.execute("SELECT * FROM calendar_events")}

    def candidates(self):
        cands, stats = prefilter_announcements(self.conn, now_utc=NOW)
        return {c["name"]: c for c in cands}, stats

    def collect(self, events, bq_events=()):
        """One check an hour before (no actual yet), one now."""
        self.poll([{**e, "actual": ""} for e in events], bq_events, at=NOW - timedelta(hours=1))
        rows = self.poll(events, bq_events)
        return (rows, *self.candidates())

    def run_with(self, direction="hausse", verdict=None, third=(None, "", "refus"), **snap):
        v = verdict or SignalVerdict(actif="BTC-USD", direction=direction, horizon_jours=1, raisons=["x"])
        out = io.StringIO()
        with patch.object(analyze, "DEFAULT_DB_PATH", self.path), \
             patch.object(analyze, "console", Console(file=out, width=400)), \
             patch.object(analyze, "call_gemini_signal", return_value=(v, "{}", None)), \
             patch.object(analyze, "call_groq_signal", return_value=(v, "{}", None)), \
             patch.object(analyze, "call_third_signal", return_value=third), \
             patch.object(analyze, "fetch_market_snapshot", return_value={**SNAP, **snap}):
            self.assertEqual(analyze.run_analysis(), 0)
        return out.getvalue(), [dict(r) for r in self.conn.execute("SELECT * FROM signals ORDER BY id")]

    def test_confirmed_and_unconfirmed_are_both_allowed(self):
        rows, cands, _ = self.collect(
            [smt("Chicago PMI", "56.6", "57", "60"), smt("Personal Income MoM", "0.3%", "0.1%", "0.5%"),
             smt("Initial Jobless Claims", "185K", "181K", "210K")],
            [bq("MNI Chicago Business Barometer", 56.6), bq("Personal Income m/m", 0.4)])
        self.assertEqual({k: r["forecast_status"] for k, r in rows.items()},
                         {"Chicago PMI": "confirmée", "Personal Income MoM": "non confirmée",
                          "Initial Jobless Claims": "non confirmée"})
        self.assertEqual(len(cands), 3)

    def test_numeric_without_smt_forecast_never_reaches_ai(self):
        for actual in ("", "$-173B"):
            _, cands, _ = self.collect([smt("Monthly Budget Statement", "", "$-284B", actual)],
                                       [bq("Federal Budget Balance", -200, "billions")])
            self.assertEqual(cands, {})
        _, cands, stats = self.collect([smt("Consumer Confidence", "", "", "90")], [bq("CB Consumer Confidence Index", 95)])
        self.assertEqual(cands, {})
        self.assertGreaterEqual(stats["blocked_no_smt_forecast"], 1)

    def test_speech_allowed_and_old_release_blocked(self):
        _, cands, _ = self.collect([smt("FOMC Minutes"), smt("Chicago PMI", "56", "57", "60", mins=16)])
        self.assertEqual(set(cands), {"FOMC Minutes"})
        self.assertEqual(cands["FOMC Minutes"]["forecast_status"], "sans_chiffre")

    def test_units(self):
        _, cands, _ = self.collect([smt("Building Permits", "990K", "1.01M", "1.10M")])
        self.assertAlmostEqual(cands["Building Permits"]["surprise_pct"], 11.11)
        for raw, mult, want in (("1.33M", "none", 1.33e6), ("500M", "billions", 0.5), ("185K", "thousands", 185),
                                ("185K", "millions", 0.185), ("0.3%", "none", 0.3)):
            self.assertAlmostEqual(scale_smt_to_biquote(raw, mult), want)

    def test_signals_labels_and_separate_stats(self):
        self.collect([smt("Chicago PMI", "56.6", "57", "60"), smt("Personal Income MoM", "0.3%", "0.1%", "0.5%")],
                     [bq("MNI Chicago Business Barometer", 56.6)])
        text, _ = self.run_with()
        self.assertIn("[confirmée] BTC-USD hausse", text)
        self.assertIn("[non confirmée] BTC-USD hausse", text)
        stats = {r["forecast_status"]: r for r in analyze.get_signal_stats_by_forecast_status(self.conn, campagne=analyze.CAMPAGNE)}
        self.assertEqual({k: r["signals_emitted"] for k, r in stats.items()}, {"confirmée": 1, "non confirmée": 1})

    def test_forecast_frozen_before_release(self):
        before = NOW - timedelta(hours=1)
        bqe = [bq("MNI Chicago Business Barometer", 56.6)]
        self.poll([smt("Chicago PMI", "56.0", "57")], bqe, at=NOW - timedelta(hours=2))
        self.poll([smt("Chicago PMI", "56.6", "57")], bqe, at=before)
        self.poll([smt("Chicago PMI", "56.6", "57")], [], at=NOW - timedelta(minutes=30), bq_err=["panne"])
        row = self.poll([smt("Chicago PMI", "59.9", "57", "60")], [])["Chicago PMI"]
        self.assertEqual((row["forecast"], row["forecast_status"]), (56.6, "confirmée"))
        self.assertEqual(row["forecast_recorded_at_utc"], before.isoformat())

    def test_unrecorded_forecast_gives_no_signal(self):
        self.poll([smt("Chicago PMI", "56.6", "57", "60")])
        cands, stats = self.candidates()
        self.assertEqual((cands, stats["blocked_forecast_not_recorded"]), ({}, 1))

    def test_first_source_wins_and_delays_are_recorded(self):
        ev, name = lambda a="": [smt("Initial Jobless Claims", "185K", "181K", a, mins=10)], "Initial Jobless Claims"
        b = lambda a: [bq(name, 185, "thousands", mins=10, actual=a, unit="none")]
        t = lambda m: NOW + timedelta(minutes=m - 10)
        self.poll(ev(), b(None), at=t(-30))
        self.assertIsNone(self.poll(ev(), b(None), at=t(1))[name]["actual"])
        row = self.poll(ev(), b(210), at=t(3))[name]
        self.assertEqual((row["actual"], row["actual_raw"], row["actual_source"], row["actual_delay_minutes"]),
                         (210, "210K", "biquote", 3))
        self.poll(ev(), b(210), at=t(7))
        row = self.poll(ev("0.212M"), b(210), at=t(9))[name]
        self.assertEqual((row["actual"], row["actual_source"]), (210, "biquote"))
        d = {x["source"]: x for x in delay_stats(self.conn)}
        self.assertEqual((d["biquote"]["median"], d["showmytrades"]["median"]), (3, 9))
        self.assertEqual((d["biquote"]["first"], d["showmytrades"]["first"]), (1, 0))

    def test_late_check_is_not_a_measured_delay_and_tie_goes_to_smt(self):
        name = "Personal Income MoM"
        b = lambda a: [bq("Personal Income m/m", 0.3, actual=a, unit="percent")]
        self.poll([smt(name, "0.3%", "0.1%")], b(None), at=NOW - timedelta(hours=1))
        row = self.poll([smt(name, "0.3%", "0.1%", "0.5%")], b(0.6), at=NOW + timedelta(minutes=30))[name]
        self.assertEqual((row["actual"], row["actual_source"]), (0.5, "showmytrades"))
        self.assertEqual([x["measured"] for x in delay_stats(self.conn)], [0, 0])

    def test_biquote_actual_survives_smt_outage(self):
        name = "Personal Income MoM"
        self.poll([smt(name, "0.3%", "0.1%")], [bq("Personal Income m/m", 0.3)], at=NOW - timedelta(hours=1))
        row = self.poll([], [bq("Personal Income m/m", 0.3, actual=0.6, unit="percent")], smt_err="panne")[name]
        self.assertEqual((row["actual"], row["actual_source"], row["forecast_status"]), (0.6, "biquote", "confirmée"))

    def test_uncertain_biquote_match_is_refused(self):
        cases = [("Personal Income MoM", "0.3%", bq("Personal Income m/m", 0.3, actual=5, unit="none")),
                 ("Consumer Prices YoY (ES)", "3.9%", bq("Consumer Prices y/y", 3.9, actual=4, unit="percent")),
                 ("EIA Distillate Stocks Change", "1M",
                  bq("EIA Distillates Stocks Change", 1, "millions", actual=2, previous=9, unit="barrel"))]
        for title, forecast, event in cases:
            sfx = "M" if "M" in forecast else "%"
            self.poll([smt(title, forecast, "1" + sfx)], [event], at=NOW - timedelta(hours=1))
            self.assertIsNone(self.poll([smt(title, forecast, "1" + sfx)], [event])[title]["actual"], title)

    def test_price_before_announcement_uses_only_finished_bars(self):
        pub = datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc)
        idx = pd.date_range(pub - timedelta(minutes=2), periods=4, freq="1min")
        df = pd.DataFrame({"Close": [98.0, 99.0, 120.0, 121.0]}, index=idx)
        self.assertEqual(price_before_announcement(df, "1m", pub), (99.0, pub))
        self.assertEqual(price_before_announcement(df, "1m", pub + timedelta(seconds=40))[0], 99.0)
        self.assertIsNone(price_before_announcement(df.iloc[2:], "1m", pub))

    def test_too_late_both_directions(self):
        for direction, price, late in (("hausse", 101.0, False), ("hausse", 101.1, True),
                                       ("baisse", 99.0, False), ("baisse", 98.9, True), ("hausse", 95.0, False)):
            lv = compute_trade_levels(price, 4.0, direction, 1, NOW, price_before=100.0)
            self.assertEqual(lv["entry_limit"], 101.0 if direction == "hausse" else 99.0)
            self.assertEqual(entry_overshoot_atr(price, lv["entry_limit"], direction, 4.0) > 0, late)

    def test_too_late_is_kept_apart(self):
        self.collect([smt("Chicago PMI", "56.6", "57", "60")], [bq("MNI Chicago Business Barometer", 56.6)])
        text, sig = self.run_with(price=103.0)
        self.assertEqual((sig[0]["status"], sig[0]["entry_limit"], sig[0]["entry_overshoot_atr"]), ("trop tard", 101.0, 0.5))
        self.assertIn("trop tard", text)
        s = analyze.get_signal_stats_by_forecast_status(self.conn, campagne=analyze.CAMPAGNE)[0]
        self.assertEqual((s["signals_emitted"], s["no_signals"], s["pending_outcomes"]), (0, 0, 0))
        self.assertEqual(analyze.get_too_late_stats(self.conn, campagne=analyze.CAMPAGNE)[0]["cases"], 1)

    def test_no_signal_when_limit_cannot_be_checked(self):
        for snap in (dict(price_before=None, price_before_time=None), dict(quote_after_announcement=False),
                     dict(price_before_time=NOW - timedelta(hours=9))):
            self.conn.execute("DELETE FROM signals")
            self.conn.commit()
            self.collect([smt("Chicago PMI", "56.6", "57", "60")])
            self.assertEqual(self.run_with(**snap)[1][0]["status"], "aucun signal", snap)

    def test_lock_prevents_two_runs(self):
        first = limites.take_lock("passage")
        self.assertIsNone(limites.take_lock("passage"))
        first.close()
        self.assertIsNotNone(limites.take_lock("passage"))

    def test_rate_limit_pauses_source_and_ai_is_capped(self):
        reply = MagicMock(status_code=429, headers={"Retry-After": "300"})
        with patch.object(limites.requests, "get", return_value=reply) as get:
            limites.http_get("biquote", "https://x")
            with self.assertRaises(limites.LimitReached):
                limites.http_get("biquote", "https://x")
            self.assertEqual(get.call_count, 1)
        for _ in range(limites.DAILY_CAPS["groq"]):
            limites.use("groq")
        with self.assertRaises(limites.LimitReached):
            limites.use("groq")

    def test_unchanged_calendar_uses_cache(self):
        full = MagicMock(status_code=200, headers={"ETag": "abc"})
        full.json.return_value = {"events": [{"id": "x"}]}
        with patch.object(limites.requests, "get", side_effect=[full, MagicMock(status_code=304, headers={})]) as get:
            self.assertEqual(forecast_verify.fetch_showmytrades_events(), ([{"id": "x"}], None))
            self.assertEqual(forecast_verify.fetch_showmytrades_events(), ([{"id": "x"}], None))
        self.assertEqual(get.call_args.kwargs["headers"]["If-None-Match"], "abc")

    def test_launcher_window_and_rhythm(self):
        self.poll([smt("Chicago PMI", "56.6", "57", mins=0), smt("Consumer Confidence", mins=0)], at=NOW - timedelta(hours=1))
        m = lambda x: NOW + timedelta(minutes=x)
        self.assertEqual([len(lanceur.nearby_events(m(x))) for x in (-16, -15, 0, 35, 36)], [0, 1, 1, 1, 0])
        self.assertEqual([lanceur.wait_seconds(m(x), [NOW]) for x in (-15, -2, 0, 16, 20)], [300, 135, 120, 120, 240])
        self.assertTrue(lanceur.is_due("dernier_complet", lanceur.FULL_EVERY, NOW))
        lanceur.write_state(dernier_complet=NOW.isoformat())
        self.assertEqual([lanceur.is_due("dernier_complet", lanceur.FULL_EVERY, m(x)) for x in (28, 30)], [False, True])

    def news(self, title, mins=5, domain="a.com", official=False, url=None):
        return dict(title=title, url=url or f"https://{domain}/{abs(hash(title))}", domain=domain, official=official,
                    theme=actualites.theme_of(title), summary=None, published=NOW - timedelta(minutes=mins))

    def test_news_themes(self):
        for title, theme in (
            ("Trump announces 25% tariffs on European cars", "droits de douane"),
            ("EU adopts new sanctions against Russian oil firms", "sanctions"),
            ("Missiles hit Kyiv overnight", "guerre"),
            ("OPEC+ agrees surprise output cut", "énergie"),
            ("Nvidia faces export ban on AI chips", "droits de douane"),
            ("Nvidia sued over chip design", "grande entreprise"),
            ("Prime minister resigns after vote", "chef d'État"),
            ("Opinion: why tariffs fail", None), ("World War II veteran turns 100", None),
            ("Apple pie recipe for winter", None), ("Presidential Message on Christmas", None),
        ):
            self.assertEqual(actualites.theme_of(title), theme, title)

    def test_news_without_duplicates(self):
        first = self.news("Trump announces 25% tariffs on European cars", 8)
        again = self.news("Trump announces 25% tariffs on cars from Europe", 3, "b.com")
        other = self.news("Missiles hit Kyiv overnight, dozens killed", 4)
        self.assertEqual(actualites.store_news(self.conn, [first, again, other], NOW), (2, 1))
        self.assertEqual(actualites.store_news(self.conn, [first, again, other], NOW), (0, 3))
        cands, _ = self.candidates()
        self.assertEqual({n: c["forecast_status"] for n, c in cands.items()},
                         {first["title"]: "imprévue recoupée", other["title"]: "imprévue source unique"})
        self.assertEqual(cands[first["title"]]["publication_age_minutes"], 8)

    def test_retelling_of_old_news_is_blocked(self):
        old = self.news("Trump announces 25% tariffs on European cars", 90)
        again = self.news("Trump announces 25% tariffs on cars from Europe", 2, "b.com")
        # The old article may also be discovered after the recent one.
        actualites.store_news(self.conn, [again], NOW)
        self.assertEqual(len(self.candidates()[0]), 1)
        actualites.store_news(self.conn, [old, self.news("Missiles hit Kyiv overnight", 16)], NOW)
        self.assertEqual({c["mode"] for c in self.candidates()[0].values()}, {"étude"})  # studied apart, no signal

    def test_news_signal_and_too_late_are_marked(self):
        for price, status in ((100.0, "signal"), (103.0, "trop tard")):
            self.conn.execute("DELETE FROM signals")
            self.conn.commit()
            actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms", official=True)], NOW)
            text, sig = self.run_with(price=price)
            self.assertEqual((sig[0]["status"], sig[0]["campagne"], sig[0]["forecast_status"]),
                             (status, "test quota max", "imprévue officielle"))
            self.assertIn("[imprévue officielle]", text)
            self.assertEqual(self.run_with(price=price)[1][1:], [])  # never analysed twice

    def test_quota_runs_out_and_keeps_a_reserve(self):
        self.collect([smt("Chicago PMI", "56.6", "57", "60")])
        actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms")], NOW)
        limites.set_cap("groq", 10)
        limites.set_cap("gptoss", 10)
        self.assertEqual([x["source_kind"] for x in self.run_with()[1]], ["calendar"])
        for source in ("groq", "gptoss"):
            limites.set_cap(source, 1)
            limites.use(source)
        self.assertEqual(limites.remaining_analyses(), 0)

    def test_gdelt_file_announced_too_early(self):
        base = "http://data.gdeltproject.org/gdeltv2/"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a.csv", "")
        missing = SimpleNamespace(status_code=404)
        index = SimpleNamespace(status_code=200, text=f"1 x {base}20261227000000.gkg.csv.zip", raise_for_status=lambda: None)
        older = SimpleNamespace(status_code=200, content=buffer.getvalue(), raise_for_status=lambda: None)
        previous = f"{base}20261226234500.gkg.csv.zip"
        with patch.object(actualites, "http_get", side_effect=[index, missing, older]):
            self.assertEqual(actualites._fetch_gdelt({}), ([], {"file": previous}))
        with patch.object(actualites, "http_get", side_effect=[index, missing]):  # already read: no second download
            self.assertEqual(actualites._fetch_gdelt({"file": previous}), ([], {"file": previous}))

    def test_gdelt_needs_exact_time(self):
        def line(extra):
            cols = [""] * 27
            cols[3], cols[4], cols[26] = "a.com", "https://a.com/x", extra
            return "\t".join(cols)
        title = "<PAGE_TITLE>Trump&#x27;s new tariffs hit steel</PAGE_TITLE>"
        items = actualites.parse_gdelt("\n".join([
            line("<PAGE_PRECISEPUBTIMESTAMP>20261226111500</PAGE_PRECISEPUBTIMESTAMP>" + title), line(title), "cassé"]))
        self.assertEqual([(i["title"], i["published"].isoformat()) for i in items],
                         [("Trump's new tariffs hit steel", "2026-12-26T11:15:00+00:00")])

    def test_public_history_has_no_third_party_content(self):
        self.collect([smt("Chicago PMI", "56.6", "57", "60")])
        title = "EU adopts new sanctions against oil firms"
        actualites.store_news(self.conn, [self.news(title, url="https://a.com/x")], NOW)
        self.run_with()
        path = Path(self.tmp.name) / "h" / "signaux.csv"
        self.assertEqual((passage_github.export_history(path), passage_github.export_history(path)), (2, 0))
        text = path.read_text()
        self.assertIn("nouvelle imprévue : sanctions,https://a.com/x", text)
        with path.open(encoding="utf-8") as f:
            self.assertEqual({r["volatilite"] for r in csv.DictReader(f)}, {"5"})
        self.assertIn("Chicago PMI", text)
        for private in (title, "56.6", "60", "100.0", "101.0"):
            self.assertNotIn(private, text.replace(NOW.isoformat()[:10], ""), private)
        self.conn.execute("DELETE FROM signals")  # even an emptied database never erases the history
        self.conn.commit()
        passage_github.export_history(path)
        self.assertEqual(path.read_text(), text)

    def test_notifications_once_with_retry_and_no_price(self):
        actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms", official=True)], NOW)
        self.run_with()
        now = datetime.fromisoformat(self.conn.execute("SELECT created_at_utc FROM signals").fetchone()[0])
        path = Path(self.tmp.name) / "n.json"
        ok = MagicMock()
        with patch.dict("os.environ", {"NTFY_SUJET": "x"}), \
             patch.object(notifications.requests, "post", side_effect=[OSError(), ok]) as post:
            results = [notifications.notify_new(now, path) for _ in range(3)]
        self.assertEqual(results, [(0, 1), (1, 0), (0, 0)])
        body = post.call_args.kwargs["json"]
        self.assertEqual((body["title"], body["priority"]), ("Signal : Bitcoin en hausse", 4))
        self.assertIn("[imprévue officielle]", body["message"])
        for private in ("100", "oil firms"):
            self.assertNotIn(private, json.dumps(body, ensure_ascii=False))

    def test_public_upcoming_has_no_figures(self):
        self.poll([smt("Chicago PMI", "56.6", "57", mins=0), smt("Consumer Confidence", mins=0)], at=NOW - timedelta(hours=1))
        path = Path(self.tmp.name) / "h" / "p.json"
        passage_github.export_upcoming(path, NOW)
        rows = json.loads(path.read_text())
        self.assertEqual([r["annonce"] for r in rows], ["Chicago PMI"])
        self.assertNotIn("56.6", path.read_text())

    def test_two_of_three_votes(self):
        v = lambda a="LMT", d="hausse", h=1: (SignalVerdict(actif=a, direction=d, horizon_jours=h), None)
        none, down = (None, "HTTP 402"), v("AUCUN", "rien", None)
        for answers, vote in (((v(), v(), v()), "3/3"), ((v(), v(), none), "2/3"), ((v(), down, v()), "2/3"), ((down, v(), v()), "2/3"),
                              ((v(), v(d="baisse"), v(h=3)), ""), ((v(), v("RTX"), none), ""), ((down, down, v()), ""), ((v(), none, none), "")):
            agreeing, got, reason = count_votes(dict(zip(("Gemini", "Qwen", "GPT-OSS"), answers)))
            self.assertEqual((got, len(agreeing)), (vote, int(vote[:1] or 0)), reason)
        self.assertTrue(count_votes({"Gemini": v(), "Qwen": none, "GPT-OSS": none})[2].startswith("erreur"))

    def test_third_ai_has_its_own_quota(self):
        busy = type("Busy", (Exception,), {"status_code": 429})
        client = MagicMock()
        client.chat.completions.with_raw_response.create.side_effect = busy()
        with patch.object(analyzer, "_get_groq_client", return_value=client):
            self.assertIsNone(analyzer.call_third_signal("x")[0])
        self.assertIsNotNone(limites.why_blocked("gptoss"))
        self.assertIsNone(limites.why_blocked("groq"))
        self.assertGreater(limites.remaining_analyses(), 0)

    def test_test_signal_is_published_apart(self):
        actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms", official=True)], NOW)
        sig = self.run_with()[1][0]
        path = Path(self.tmp.name) / "test.csv"
        self.conn.execute("DELETE FROM signals")
        self.conn.commit()
        passage_github.record_test(sig)
        self.assertEqual(passage_github.export_history(Path(self.tmp.name) / "vide.csv"), 0)
        passage_github.export_test(path)
        row = next(csv.DictReader(path.open(encoding="utf-8")))
        self.assertEqual((row["campagne"], row["statut"], row["actif"], row["lien"]), ("TEST", "signal", "BTC-USD", ""))
        self.assertNotIn("100.0", path.read_text())

    def test_first_real_signal_ends_the_tests(self):
        actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms", official=True)], NOW)
        sig = self.run_with()[1][0]
        self.conn.execute("DELETE FROM signals")
        self.conn.commit()
        path, sent = Path(self.tmp.name) / "test.csv", Path(self.tmp.name) / "n.json"
        passage_github.record_test(sig)
        self.conn.execute("UPDATE signals SET etat = 'annulé', etat_vu_utc = ?", (NOW.isoformat(),))
        self.conn.commit()
        add = lambda status: insert_signal(self.conn, {k: v for k, v in sig.items() if k not in ("id", "outcome_status")} | {"is_test": 0, "status": status})
        for status in ("aucun signal", "trop tard"):  # not a signal: the TEST card stays
            add(status)
        self.conn.execute("UPDATE signals SET created_at_utc = '2020-01-01T00:00:00+00:00' WHERE is_test = 0")
        self.conn.commit()
        passage_github.export_test(path)
        self.assertTrue(path.exists())
        with patch.object(notifications, "send") as send:
            self.assertEqual(notifications.notify_new(NOW, sent), (1, 0))
            self.assertTrue(send.call_args[0][0].startswith("TEST : Annulé"))
            sent.unlink()
            add("signal")
            self.conn.execute("UPDATE signals SET created_at_utc = ? WHERE is_test = 0 AND status = 'signal'", (NOW.isoformat(),))
            self.conn.commit()
            send.reset_mock()
            self.assertEqual(notifications.notify_new(NOW, sent), (1, 0))
            self.assertNotIn("TEST", send.call_args[0][0])
            for _ in range(2):  # removed, and never back
                passage_github.export_test(path)
                self.assertFalse(path.exists())
            send.reset_mock()
            with patch.object(essai_annonce, "run") as run, patch.object(passage_github.etat, "restore") as restore, redirect_stdout(io.StringIO()):
                self.assertEqual(essai_annonce.main(True), 0)
                for name in ("TEST_ANNONCE", "TEST_NOTIFICATION"):
                    with patch.dict("os.environ", {name: "true"}):
                        self.assertEqual(passage_github.main(), 0)
            for call in (run, restore, send):
                call.assert_not_called()
        # The published history alone is enough: a fresh copy of the project has no database.
        self.conn.execute("DELETE FROM signals WHERE is_test = 0")
        self.conn.commit()
        self.assertFalse(lanceur.tests_over())
        lanceur.HISTORY.write_text("date_utc,statut\nx,signal\n")
        self.assertTrue(lanceur.tests_over())

    def test_statistics_never_contain_a_test(self):
        actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms", official=True)], NOW)
        sig = self.run_with()[1][0]
        self.conn.execute("DELETE FROM signals")
        self.conn.commit()
        now, path = datetime.fromisoformat(sig["created_at_utc"]) + timedelta(hours=2), Path(self.tmp.name) / "h.csv"
        passage_github.record_test(sig)
        self.conn.execute("UPDATE signals SET etat = 'annulé'")
        self.conn.commit()
        self.assertEqual({k: systeme.month(now)[k] for k in ("analyses", "a_part", "signaux", "annules")}, dict.fromkeys(("analyses", "a_part", "signaux", "annules"), 0))
        with patch.object(suivi, "fetch_bars", side_effect=AssertionError("cours demandé pour un TEST")):
            self.assertEqual(verification.check(now), (0, 0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM verifications").fetchone()[0], 0)
        self.assertEqual(passage_github.export_history(path), 0)
        self.assertNotIn("TEST", path.read_text() if path.exists() else "")
        insert_signal(self.conn, {k: v for k, v in sig.items() if k not in ("id", "outcome_status")})
        self.conn.commit()
        self.assertEqual((systeme.month(now)["analyses"], systeme.month(now)["signaux"], systeme.month(now)["annules"]), (1, 1, 0))

    def follow_case(self, direction, bars, at=20, days=1, symbol="BTC-USD", status="signal"):
        """Signal at price 100 (ATR 4): stop 97 and limit 101 when rising, 103 and 99 when falling.
        Bars are written for a rise (minutes after the signal, low, high, close) and mirrored for a fall."""
        t0 = NOW - timedelta(minutes=30)
        levels = compute_trade_levels(100.0, 4.0, direction, days, t0, 100.0)
        self.conn.execute("DELETE FROM signals")
        self.conn.execute(
            """INSERT INTO signals (created_at_utc, created_at_paris, run_date_paris, is_test, status, symbol, direction, horizon_jours,
                 source_kind, event_name, event_uid, entry_limit, stop_loss, take_profit, expires_at_utc, campagne, forecast_status,
                 prompt_version, prompt_sha256, prompt_text, event_time_paris, status_reason, gemini_model, groq_model)
               VALUES (?, '', '', 0, ?, ?, ?, ?, 'calendar', 'Chicago PMI', 'u1', ?, ?, ?, ?, 'test quota max', 'confirmée', '', '', '', '', '', '', '')""",
            (t0.isoformat(), status, symbol, direction, days, levels["entry_limit"], levels["stop_loss"], levels["take_profit"], levels["expires_at_utc"]))
        self.conn.commit()
        return self.follow_again(bars, at)

    def follow_again(self, bars, at=20):
        t0 = NOW - timedelta(minutes=30)
        falling = self.conn.execute("SELECT direction FROM signals").fetchone()[0] == "baisse"
        made = [(t0 + timedelta(minutes=m), timedelta(minutes=1), *((200 - hi, 200 - lo, 200 - c) if falling else (lo, hi, c)))
                for m, lo, hi, c in bars]
        with patch.object(suivi, "fetch_bars", return_value=made) as fetch:
            self.counts = suivi.follow(t0 + timedelta(minutes=at))
        self.fetched = fetch.called
        return self.conn.execute("SELECT * FROM signals").fetchone()

    def test_stop_cancels_for_good_both_directions(self):
        quiet, touched, back = (1, 99, 100.5, 100), (5, 96.9, 100, 99), (9, 100, 100.5, 100.2)
        for way in ("hausse", "baisse"):
            with self.subTest(way):
                self.assertFalse(self.follow_case(way, [quiet])["etat"])
                r = self.follow_again([quiet, touched, back])
                self.assertEqual((r["etat"], self.counts), ("annulé", (1, 1, 0)))
                self.assertEqual(datetime.fromisoformat(r["etat_utc"]), NOW - timedelta(minutes=25))
                self.assertEqual(self.follow_again([quiet, back])["etat"], "annulé")  # the price came back
                self.assertFalse(self.fetched)
                self.assertEqual(self.follow_case(way, [(5, 97, 100, 99)])["etat"], "annulé")  # exactly the stop
                # Before the signal, or inside the bar running at the signal: only its close counts.
                self.assertFalse(self.follow_case(way, [(-5, 90, 100, 99), (-0.5, 90, 100, 99), quiet])["etat"])
                self.assertEqual(self.follow_case(way, [(-0.5, 90, 100, 96), quiet])["etat"], "annulé")

    def test_limit_passed_is_too_late_until_price_returns(self):
        for way in ("hausse", "baisse"):
            with self.subTest(way):
                self.assertEqual(self.follow_case(way, [(1, 100, 102, 101.5)])["etat"], "trop tard")
                self.assertEqual(self.follow_again([(1, 100, 102, 101.5), (2, 100, 101, 100.4)])["etat"], "")
                r = self.follow_again([(1, 100, 102, 101.5), (2, 96, 101, 96.5), (3, 101, 103, 102)])
                self.assertEqual(r["etat"], "annulé")
                self.assertEqual(self.follow_case(way, [(1, 96, 102, 100)], status="trop tard")["etat"], "annulé")

    def test_follow_after_end_closed_market_and_network_error(self):
        late = [(1, 99, 100.5, 100), (24 * 60 + 5, 90, 100, 95)]
        self.assertFalse(self.follow_case("hausse", late, at=24 * 60 + 10)["etat"])  # touched after the end
        with patch.object(suivi, "is_market_open", return_value=(False, "")):
            self.follow_case("hausse", [(1, 99, 100.5, 100)])
            self.follow_again([(1, 99, 100.5, 100)], at=25)
            self.assertFalse(self.fetched)
        with patch.object(suivi, "fetch_bars", side_effect=OSError()):
            self.assertEqual(suivi.follow(NOW), (0, 0, 1))
        self.assertEqual(self.follow_again([(1, 90, 100, 99)])["etat"], "annulé")  # caught up at the next run

    def test_cancelled_is_published_and_notified_once(self):
        path, sent = Path(self.tmp.name) / "h.csv", Path(self.tmp.name) / "n.json"
        for way in ("hausse", "baisse"):
            with self.subTest(way):
                for f in (path, sent):
                    f.unlink(missing_ok=True)
                self.follow_case(way, [(1, 99, 100.5, 100)])
                self.assertEqual(passage_github.export_history(path), 1)
                self.follow_again([(5, 96, 100, 99)])
                self.assertEqual(passage_github.export_history(path), 0)
                row, = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8")))
                self.assertEqual((row["statut"], row["etat"]), ("signal", "annulé"))
                self.conn.execute("UPDATE signals SET etat = ''")  # even then, the public state never goes back
                self.conn.commit()
                before = path.read_text()
                passage_github.export_history(path)
                self.assertEqual(path.read_text(), before)
                self.conn.execute("UPDATE signals SET etat = 'annulé'")
                self.conn.commit()
                with patch.object(notifications, "send") as send:
                    now = NOW - timedelta(minutes=5)
                    self.assertEqual([notifications.notify_new(now, sent)[0] for _ in range(2)], [1, 0])
                title, body, *_ = send.call_args.args
                self.assertEqual(title, f"Annulé : Bitcoin en {way}")
                for private in ("97", "103", "96", "104"):
                    self.assertNotIn(private, body)

    def test_system_report_counts_only_real_things(self):
        limites.count("ntfy")
        limites.use("gemini")
        limites.use("groq")
        limites.announce("groq", 100, 88)   # the service has seen 12 calls, this program 1
        limites.announce("gptoss", 100)
        got = {c["nom"]: (c["utilise"], c["limite"]) for c in systeme.counters()}
        self.assertEqual(got, {"Gemini": (1, None), "Qwen": (12, 100), "GPT-OSS": (0, 100), "ntfy": (1, None)})
        refusal = type("Refus", (Exception,), {"code": 429})(
            "{'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier', 'quotaDimensions': {'model': 'x'}, 'quotaValue': '321'}")
        limites.pause_if_rate_limited("gemini", refusal)
        self.assertEqual(systeme.counters()[0]["limite"], 321)
        with patch.object(limites, "today", return_value="2099-01-01"):
            self.assertEqual({c["nom"]: (c["utilise"], c["limite"]) for c in systeme.counters()}["Qwen"], (0, 100))

    def test_system_report_sources_and_month(self):
        def run(collector, minutes, error=None):
            t = (NOW - timedelta(minutes=minutes)).isoformat()
            self.conn.execute("INSERT INTO collection_runs (started_at_utc, finished_at_utc, collector, status, fetched_count, "
                              "inserted_count, updated_count, skipped_count, error_message) VALUES (?,?,?,?,1,3,0,0,?)",
                              (t, t, collector, "partial" if error else "ok", error))
        run("annonces_imprevues", 10)
        run("annonces_imprevues", 5, "gdelt: HTTPError: 404; Kremlin: Timeout: x")
        run("calendar_showmytrades", 5, "biquote (US): Timeout: x")
        self.follow_case("hausse", [(5, 90, 100, 99)])
        got = {s["nom"]: s for s in systeme.sources()}
        self.assertEqual([n for n, s in got.items() if s["verif_utc"] and not s["ok"]], ["biquote", "GDELT (presse)", "Kremlin"])
        self.assertEqual(got["Kremlin"]["succes_utc"], (NOW - timedelta(minutes=10)).isoformat())
        self.assertIsNone(got["Yahoo Finance"]["verif_utc"])
        report = systeme.build()
        if NOW.astimezone(systeme.PARIS).day > 1:
            m = report["mois"]
            self.assertEqual((m["annonces"], m["analyses"], m["signaux"], m["annules"]), (6, 1, 1, 1))
        self.assertNotRegex(json.dumps(report), r"97|103|gsk_|AIza|github_pat")

    def test_source_needs_ten_fast_measures(self):
        self.fast.stop()
        at = lambda m: NOW + timedelta(minutes=m)
        def read(source, start, delay, count=10):
            for n in range(count):
                retards.record(self.conn, source, [(f"{source}{start + n}", at(start + n - delay))], at(start + n))
        retards.record(self.conn, "SEC", [("vieux", at(-900))], at(0))  # first reading: not measured
        self.assertEqual(retards.state(self.conn, "SEC"), {"mesures": 0, "mediane": None, "etat": "essai"})
        read("SEC", 1, 3, 9)
        self.assertEqual(retards.state(self.conn, "SEC")["etat"], "essai")
        read("SEC", 10, 3, 1)
        self.assertEqual(retards.state(self.conn, "SEC"), {"mesures": 10, "mediane": 3.0, "etat": "autorisée"})
        retards.record(self.conn, "SEC", [("après une coupure", at(20))], at(200))
        self.assertEqual(retards.state(self.conn, "SEC")["mesures"], 10)
        read("SEC", 201, 40, 25)  # it became slow: the right is lost
        self.assertEqual(retards.state(self.conn, "SEC")["etat"], "lente")
        retards.record(self.conn, "Kremlin", [], at(0))  # unchanged feed, then all its old items at once
        retards.record(self.conn, "Kremlin", [("k1", at(-900)), ("k2", at(-800))], at(5))
        self.assertEqual(retards.state(self.conn, "Kremlin")["mesures"], 0)
        retards.record(self.conn, "Kremlin", [("k3", at(6))], at(10))
        self.assertEqual(retards.state(self.conn, "Kremlin"), {"mesures": 1, "mediane": 4.0, "etat": "essai"})
        retards.record(self.conn, "gdelt", [], at(0))
        read("gdelt", 1, 1, 12)  # removed from signals, even if it were fast
        self.assertEqual(retards.state(self.conn, "gdelt")["etat"], "retirée")

    def test_bank_feeds_are_measured_without_the_technical_one(self):
        self.fast.stop()
        row = lambda uid, feed, t: dict(item_uid=uid, feed_name=feed, published_at_utc=t.isoformat())
        ecb = "ECB Press Releases & Speeches"
        collect.measure_banks(self.conn, [row("a", ecb, NOW - timedelta(days=1))], [], NOW)
        later = NOW + timedelta(minutes=5)
        rows = [row("b", ecb, NOW), row("c", "ECB Market Information Dissemination (MID)", NOW)]
        collect.measure_banks(self.conn, rows, ["FRB Monetary Policy: Timeout: x"], later)
        self.assertEqual(retards.state(self.conn, "BCE"), {"mesures": 1, "mediane": 5.0, "etat": "essai"})
        reads = {r["source"]: r["last_read_utc"] for r in self.conn.execute("SELECT * FROM source_reads")}
        self.assertEqual(reads, {"FED": NOW.isoformat(), "BCE": later.isoformat()})  # a failed reading is not a reading

    def test_trial_and_late_news_never_give_a_signal(self):
        self.fast.stop()
        title = "EU adopts new sanctions against oil firms"
        for mins, mode in ((5, "essai"), (40, "étude")):
            for table in ("signals", "news_items"):
                self.conn.execute(f"DELETE FROM {table}")
            self.conn.commit()
            actualites.store_news(self.conn, [self.news(title, mins, official=True)], NOW)
            sig = self.run_with()[1][0]
            self.assertEqual((sig["status"], sig["mode"], sig["symbol"], sig["vote"]), ("aucun signal", mode, "BTC-USD", "2/3"))
            self.assertIsNone(sig["entry_limit"])
        self.assertEqual(passage_github.export_history(Path(self.tmp.name) / "m.csv"), 1)
        self.assertIn(",étude", (Path(self.tmp.name) / "m.csv").read_text())
        self.conn.execute("DELETE FROM news_items")
        self.conn.commit()
        actualites.store_news(self.conn, [self.news(title, 130)], NOW)
        self.assertEqual(self.candidates()[0], {})

    def test_fast_source_wins_over_gdelt_for_the_same_story(self):
        states = lambda conn, s: {"etat": retards.REMOVED if s == "gdelt" else retards.ALLOWED}
        slow = {**self.news("Trump announces 25% tariffs on European cars", 9), "origin": "gdelt"}
        with patch.object(retards, "state", side_effect=states):
            actualites.store_news(self.conn, [slow], NOW)
            self.assertEqual([c["mode"] for c in self.candidates()[0].values()], ["étude"])
            actualites.store_news(self.conn, [{**self.news("Trump announces 25% tariffs on cars from Europe", 6, "b.com"), "origin": "Alpaca"}], NOW)
            self.assertEqual([(c["mode"], c["origin"]) for c in self.candidates()[0].values()], [("", "Alpaca")])

    def test_alpaca_never_gives_a_signal_whatever_its_own_clock_says(self):
        self.fast.stop()
        old = [(f"a{i}", NOW - timedelta(days=1)) for i in range(2)]
        retards.record(self.conn, "Alpaca", old, NOW - timedelta(minutes=5))
        retards.record(self.conn, "Alpaca", old + [(f"b{i}", NOW - timedelta(minutes=4)) for i in range(12)], NOW)
        self.assertEqual(retards.state(self.conn, "Alpaca")["etat"], retards.SLOW)
        actualites.store_news(self.conn, [{**self.news("Trump announces 25% tariffs on European cars", 4), "origin": "Alpaca"}], NOW)
        self.assertEqual([c["mode"] for c in self.candidates()[0].values()], ["étude"])

    def test_quota_is_spread_over_the_day(self):
        item = lambda i, mode, theme="sanctions": dict(event_uid=str(i), source_kind="imprevue", mode=mode, event_type=theme)
        many = lambda mode, **k: [item(i, mode, **k) for i in range(20)]
        pick = lambda c: len(analyze.choose(self.conn, c, 20, NOW))
        with patch.object(analyze, "is_market_open", return_value=(False, "")):
            self.assertEqual((pick(many("")), pick(many("essai")), pick(many("étude"))), (12, 4, 3))
            self.assertEqual(pick(many("", theme="société américaine")), 4)
        limites.set_cap("groq", 30)
        limites.set_cap("gptoss", 30)
        self.assertEqual((pick(many("")), pick(many("essai"))), (12, 0))

    def test_sec_reports(self):
        entry = lambda form, name, cik, item: (
            f"<entry><title>{form} - {name} ({cik}) (Filer)</title><link rel='alternate' href='https://www.sec.gov/Archives/{cik}-index.htm'/>"
            f"<summary type='html'>&lt;b&gt;Filed:&lt;/b&gt; 2026-12-23 &lt;br&gt;Item {item}\n&lt;br&gt;Item 9.01: Financial Statements and Exhibits</summary>"
            "<updated>2026-12-23T17:27:01-05:00</updated></entry>")
        raw = ("<feed xmlns='http://www.w3.org/2005/Atom'>" + entry("8-K", "IONIS INC", "0000874015", "1.01: Entry into a Material Definitive Agreement")
               + entry("8-K", "TINY CORP", "0000000009", "1.01: Entry into a Material Definitive Agreement")
               + entry("8-K", "IONIS INC", "0000874015", "5.07: Submission of Matters to a Vote") + entry("424B2", "BANK", "0000000001", "x") + "</feed>").encode()
        got = actualites.parse_sec(raw, {"874015": "IONS"})
        self.assertEqual([(i["title"], i["theme"]) for i in got][:2],
                         [("IONIS INC (IONS) : Entry into a Material Definitive Agreement", "société américaine"),
                          ("TINY CORP : Entry into a Material Definitive Agreement", None)])
        self.assertEqual((len(got), got[2]["theme"], got[0]["published"].isoformat()), (3, None, "2026-12-23T22:27:01+00:00"))
        page = """<table><tr><td>8-K</td><td><a href="/ix?doc=/Archives/a/r.htm">r</a></td></tr>
                  <tr><td>PRESS</td><td><a href="/Archives/a/p.htm">p</a></td><td>EX-99.1</td></tr></table>"""
        body = "<html><head><title>t</title></head><body><p>Ionis signs a deal.</p></body></html>"
        with patch.object(actualites, "_sec_get", side_effect=[SimpleNamespace(text=page), SimpleNamespace(text=body)]) as get:
            self.assertEqual(actualites.sec_text("https://www.sec.gov/x"), "Ionis signs a deal.")
        self.assertEqual(get.call_args[0][0], "https://www.sec.gov/Archives/a/p.htm")

    def test_sec_evening_report_is_public_the_next_working_morning(self):
        at = lambda text: datetime.fromisoformat(text)
        public = lambda accepted, filed: actualites._sec_public_time(at(accepted), f"Filed: {filed} AccNo: 1").isoformat()
        self.assertEqual(public("2026-12-24T00:25:28+00:00", "2026-12-28"), "2026-12-28T11:00:00+00:00")
        self.assertEqual(public("2026-12-24T00:25:28+00:00", "2026-12-23"), "2026-12-24T00:25:28+00:00")  # same evening in New York
        self.assertEqual(public("2026-07-01T22:10:00+00:00", "2026-07-02"), "2026-07-02T10:00:00+00:00")  # summer time
        self.assertEqual(actualites._sec_public_time(at("2026-12-28T14:00:00+00:00"), "").isoformat(), "2026-12-28T14:00:00+00:00")

    def test_sec_report_without_release_skips_the_cover_page(self):
        index = '<table><tr><td>8-K</td><td><a href="/ix?doc=/Archives/a/r.htm">r.htm</a></td></tr></table>'
        report = "<html><body>FORM 8-K CURRENT REPORT Commission File Number <p>Item 1.01 Entry into an agreement. Terms.</p></body></html>"
        with patch.object(actualites, "_sec_get", side_effect=[SimpleNamespace(text=index), SimpleNamespace(text=report)]):
            self.assertEqual(actualites.sec_text("https://www.sec.gov/x"), "Item 1.01 Entry into an agreement. Terms.")

    def test_alpaca_news(self):
        row = lambda title, *symbols: dict(headline=title, url=f"https://www.benzinga.com/{len(title)}", created_at="2026-12-28T14:00:00Z", symbols=symbols, summary="")
        got = actualites.parse_alpaca([row("Ionis signs a licensing agreement", "IONS"), row("Tiny Corp signs an agreement", "TINY"),
                                       row("Morgan Stanley Maintains Buy on Ionis", "IONS"), row("Trump announces 25% tariffs on cars"),
                                       {"headline": "sans date"}], {"IONS"})
        self.assertEqual([i["theme"] for i in got], ["actualité boursière", None, None, "droits de douane"])
        self.assertIn("IONS", got[0]["summary"])

    def test_sources_stay_off_without_their_setting(self):
        with patch.dict(actualites.os.environ, {"SEC_CONTACT": "", "ALPACA_KEY": "x", "ALPACA_SECRET": ""}):
            self.assertEqual(actualites.active_sources(), {"SEC": False, "Alpaca": False})
            self.assertEqual([s["nom"] for s in systeme.sources() if s.get("inactive")], ["SEC", "Alpaca"])

    def test_direction_is_checked_three_times(self):
        t0 = NOW - timedelta(days=4)
        bar = lambda after, close: (t0 + after, timedelta(minutes=5), close, close, close)
        h, d = timedelta(hours=1), timedelta(days=1)
        bars = [bar(-timedelta(minutes=5), 100), bar(timedelta(0), 500), bar(h - timedelta(minutes=5), 101), bar(d, 99), bar(3 * d + 5 * h, 100)]
        for direction, want in (("hausse", {"1h": "bon", "1j": "mauvais", "3j": "mauvais"}), ("baisse", {"1h": "mauvais", "1j": "bon", "3j": "mauvais"})):
            self.conn.execute("DELETE FROM verifications")
            self.follow_case(direction, [])
            self.conn.execute("UPDATE signals SET created_at_utc = ?, vote = '2/3', gemini_actif = 'BTC-USD', gemini_direction = 'hausse', groq_actif = 'AUCUN', "
                              "groq_direction = 'rien'", (t0.isoformat(),))
            self.conn.commit()
            with patch.object(suivi, "fetch_bars", return_value=bars):
                self.assertEqual(verification.check(t0 + timedelta(minutes=70)), (0, 0))  # free quotes are late: not final yet
                verification.check(t0 + 2 * h)
                self.assertEqual(verification.rates()["accord"][0]["1h"], [int(direction == "hausse"), 1])
                self.assertEqual(verification.check(NOW), (4, 0))  # two steps, common opinion and Gemini
            got = {r["echeance"]: r["resultat"] for r in self.conn.execute("SELECT * FROM verifications WHERE qui = 'accord'")}
            self.assertEqual(got, want)
            rates = verification.rates()
            self.assertEqual([i["nom"] for i in rates["ia"] if i["1h"][1]], ["Gemini"])
        path = Path(self.tmp.name) / "h" / "reussite.json"
        verification.export(path)
        self.assertNotRegex(path.read_text(), r"\b(?:99|100|101|500)\b")

    def test_same_bet_within_three_hours_counts_once(self):
        def bet(n, hours, result, symbol="GC=F", direction="hausse", who="accord", step="1h", mode="étude"):
            return dict(signal_id=n, qui=who, echeance=step, symbol=symbol, direction=direction, resultat=result, mode=mode, status="aucun signal",
                        depart_utc=(NOW + timedelta(hours=hours)).isoformat())
        ids = lambda *bets: [b["signal_id"] for b in verification.distinct(list(bets))]
        self.assertEqual(ids(bet(3, 2.9, "bon"), bet(1, 0, "mauvais"), bet(2, 1, "bon")), [1])  # the first one, whatever the results
        self.assertEqual(ids(*(bet(n, 2 * n, "bon") for n in range(5))), [0, 2, 4])  # 3 hours from the bet kept, not from the last repeat
        self.assertEqual(ids(bet(1, 0, "bon"), bet(2, 3, "bon")), [1, 2])
        self.assertEqual(ids(bet(1, 0, None), bet(2, 1, "bon")), [1])  # still waiting: its repeat does not replace it
        self.assertEqual(ids(bet(1, 0, "impossible"), bet(2, 1, "bon")), [2])
        self.assertEqual(ids(bet(1, 0, "bon"), bet(2, 1, "bon", direction="baisse"), bet(3, 1, "bon", symbol="LMT"), bet(4, 1, "bon", who="Qwen"),
                             bet(5, 1, "bon", step="1j"), bet(6, 1, "bon", mode="")), [1, 2, 3, 4, 5, 6])

    def test_check_waits_for_the_market_then_gives_up(self):
        t0 = NOW - timedelta(days=2)
        self.follow_case("hausse", [])
        self.conn.execute("UPDATE signals SET created_at_utc = ?, vote = '2/3'", (t0.isoformat(),))
        self.conn.commit()
        with patch.object(suivi, "fetch_bars", return_value=[(t0 - timedelta(days=1), timedelta(minutes=5), 1, 1, 1)]) as fetch:
            self.assertEqual(verification.check(NOW), (0, 0))
            verification.check(NOW + timedelta(minutes=5))
            self.assertEqual(fetch.call_count, 1)  # at most once an hour
            verification.check(NOW + timedelta(days=12))
        self.assertEqual({r[0] for r in self.conn.execute("SELECT resultat FROM verifications")}, {"impossible"})

    def test_stock_symbol_company_size_and_liquidity(self):
        good = dict(quoteType="EQUITY", exchange="NYQ", country="United States", longName="Lockheed Martin Corporation", marketCap=1e11, traded=5e8)
        paris = dict(good, exchange="PAR", country="Netherlands", longName="Airbus SE")
        for symbol, data, name, ok in (
            ("LMT", good, "Lockheed Martin", True), ("AIR.PA", paris, "Airbus", True), ("LMT", good, "Boeing", False), ("LMT", good, "", False),
            ("LMT", dict(good, marketCap=1.9e9), "Lockheed", False), ("LMT", dict(good, traded=9e6), "Lockheed", False),
            ("TSM", dict(good, country="Taiwan"), "Lockheed", False), ("SPY", dict(good, quoteType="ETF"), "Lockheed", False), ("ZZZ", {}, "Z", False),
        ):
            with patch.object(actions, "lookup", return_value=data):
                self.assertEqual(actions.verify(symbol, [name])[0] is not None, ok, (symbol, name))
        self.assertEqual([actions.normalize(x) for x in ("brk.b", "$aapl", "air.pa", "GC=F")], ["BRK-B", "AAPL", "AIR.PA", "GC=F"])
        for bad in ("SAP.DE", "DROP TABLE", "", "^GSPC"):
            with self.assertRaises(ValueError):
                actions.normalize(bad)

    def test_stock_signal_carries_explanation_vote_and_risk(self):
        v = SignalVerdict(actif="LMT", entreprise="Lockheed Martin", direction="hausse", horizon_jours=3,
                          explication="Une grosse commande peut augmenter ses ventes.", risque="La commande peut être annulée.")
        actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms", official=True)], NOW)
        with patch.object(actions, "verify", return_value=("Lockheed Martin Corporation", "")):
            sig = self.run_with(verdict=v, third=(v, "{}", None))[1][0]
        self.assertEqual((sig["status"], sig["vote"], sig["nom_actif"]), ("signal", "3/3", "Lockheed Martin Corporation"))
        title, body, *_ = notifications.compose(sig)
        self.assertEqual(title, "Signal : Lockheed Martin Corporation en hausse")
        for part in ("Accord 3/3", v.explication, "Risque : " + v.risque):
            self.assertIn(part, body)
        path = Path(self.tmp.name) / "h.csv"
        path.write_text("date_utc,annonce,lien\n2026-01-01,ancienne,\n")  # an older file keeps its lines
        passage_github.export_history(path)
        rows = list(csv.DictReader(path.open(encoding="utf-8")))
        self.assertEqual([r["annonce"] for r in rows], ["ancienne", "nouvelle imprévue : sanctions"])
        self.assertEqual((rows[1]["vote"], rows[1]["explication"], rows[1]["risque"]), ("3/3", v.explication, v.risque))

    def test_announcement_is_kept_when_ais_do_not_answer(self):
        actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms", official=True)], NOW)
        with patch.object(analyze, "DEFAULT_DB_PATH", self.path), patch.object(analyze, "console", Console(file=io.StringIO())), \
             patch.object(analyze.sys, "stderr", io.StringIO()), \
             patch.multiple(analyze, **{f"call_{n}_signal": MagicMock(return_value=(None, "", "503")) for n in ("gemini", "groq", "third")}):
            self.assertEqual(analyze.run_analysis(), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0], 0)
        self.assertEqual(self.run_with()[1][0]["status"], "signal")  # next run

    def test_gemini_overload_is_retried_once(self):
        busy = type("Busy", (Exception,), {"code": 503})
        client = MagicMock()
        client.models.generate_content.side_effect = [busy(), SimpleNamespace(text="ok")]
        with patch.object(analyzer, "_get_gemini_client", return_value=client):
            self.assertEqual(analyzer._ask_gemini("x"), "ok")

    def test_refused_stock_gives_no_signal(self):
        v = SignalVerdict(actif="LMT", entreprise="x", direction="hausse", horizon_jours=1)
        actualites.store_news(self.conn, [self.news("EU adopts new sanctions against oil firms", official=True)], NOW)
        with patch.object(actions, "verify", return_value=(None, "LMT est trop petite")):
            sig = self.run_with(verdict=v)[1][0]
        self.assertEqual((sig["status"], sig["symbol"]), ("aucun signal", None))
        self.assertIn("trop petite", sig["status_reason"])

    def test_published_text_has_no_figure_link_or_headline(self):
        title = "EU adopts new sanctions against several Russian oil firms today"
        for bad in ("Le cours peut gagner 5 dollars bientôt.", "Voir https://spam.example pour gagner.",
                    "Car EU adopts new sanctions against several Russian oil firms.", "court"):
            self.assertEqual(public_text([bad], title, "secours"), "secours")
        self.assertEqual(public_text(["x", "Une phrase simple et correcte."], title, "secours"), "Une phrase simple et correcte.")

    def test_state_survives_encryption(self):
        base, dest = Path(self.tmp.name) / "a", Path(self.tmp.name) / "b"
        (base / "data").mkdir(parents=True)
        (base / "data" / "limites.json").write_text("{}")
        conn = get_connection(base / "data" / "veille_bourse.db")
        init_db(conn)
        with patch.dict("os.environ", {"ETAT_CLE": etat.Fernet.generate_key().decode()}):
            blob = etat.cipher().encrypt(etat.pack(base))
            etat.unpack(etat.cipher().decrypt(blob), dest)
        conn.close()
        self.assertNotIn(b"SQLite", blob)
        self.assertTrue((dest / "data" / "limites.json").exists())


if __name__ == "__main__":
    unittest.main()
