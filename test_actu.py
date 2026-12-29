import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import actu
import etat
import passage_github

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)


def rss(*items):
    return ("<rss><channel>" + "".join(f"<item><title>{t}</title><link>{l}</link><pubDate>{d:%a, %d %b %Y %H:%M:%S} GMT</pubDate></item>" for t, l, d in items) + "</channel></rss>").encode()


def item(title, hours=1, source="A", **more):
    return {"titre": title, "lien": "https://x.fr/" + actu.plain(title).replace(" ", "-"), "source": source, "date_utc": (NOW - timedelta(hours=hours)).isoformat(),
            "themes": actu.themes(title, "monde"), **more}


class Actu(unittest.TestCase):
    def test_themes(self):
        section = lambda t, z="": {actu.THEMES[k][0] for k in actu.themes(t, z)}
        self.assertEqual(section("Grève à la SNCF en France : le préavis est maintenu"), {"france"})
        self.assertEqual(section("Trump relève les droits de douane"), {"economie"} | section("Trump relève les droits de douane") - {"france"})
        self.assertIn("international", section("Frappes russes sur Kiev"))
        self.assertEqual(section("Pékin et Washington prolongent leur trêve commerciale"), {"economie"})
        self.assertEqual(section("Les guerres culturelles d'un parti politique au Canada"), set())
        self.assertEqual(section("Recette de la bûche de Noël", "france"), set())
        self.assertNotIn("france", section("Grève générale en Allemagne", "france"))

    def test_one_box_per_event(self):
        boxes = actu.group([item("Frappes américaines à Cuba : pourquoi maintenant ?", 1), item("Washington frappe des cibles militaires à La Havane", 3),
                            item("Frappes russes sur Kiev", 2), item("Une première secrétaire générale à l'ONU", 4)])
        self.assertEqual([len(b) for b in boxes], [2, 1, 1])
        self.assertEqual([b[0]["date_utc"] for b in boxes], sorted((b[0]["date_utc"] for b in boxes), reverse=True))
        self.assertEqual(len(actu.group([item("Frappes sur Cuba", 1), item("Frappes sur Cuba", 80)])), 2)

    def test_only_safe_recent_links_and_no_article_text(self):
        got = actu.parse(rss(("Guerre en Ukraine", "https://a.fr/1", NOW), ("Guerre en Ukraine 2", "javascript:alert(1)", NOW),
                             ("Guerre en Ukraine 3", "https://a.fr/3", NOW - timedelta(days=9))), actu.FEEDS[0], NOW)
        self.assertEqual([i["lien"] for i in got], ["https://a.fr/1"])
        self.assertEqual(set(got[0]), {"titre", "lien", "source", "date_utc", "themes"})

    def test_a_broken_feed_keeps_the_previous_articles(self):
        old = {"cases": [{"articles": [item("Frappes russes sur Kiev", 5), item("Frappes russes sur Kiev, bilan", 24 * 8)]}]}
        with mock.patch.object(actu, "read", side_effect=OSError("secret")), mock.patch.object(actu, "sec_results", side_effect=OSError), \
                mock.patch.object(actu, "HOURLY_JOBS", (("Insee", mock.Mock(side_effect=OSError)),)):
            got = actu.build(old, now=NOW)
        self.assertEqual(sum(len(c["articles"]) for c in got["cases"]), 1)
        self.assertFalse(any(s["ok"] for s in got["sources"]))
        self.assertNotIn("secret", str(got))

    def test_link_to_our_analysis(self):
        row = lambda **k: {"date_utc": (NOW - timedelta(hours=2)).isoformat(), "annonce": "nouvelle imprévue : guerre", "lien": "", **k}
        box = [item("Frappes américaines à Cuba", 1)]
        self.assertIsNotNone(actu.find_analysis(box, [row(lien="https://x.com/us-strikes-cuba")]))
        self.assertIsNone(actu.find_analysis(box, [row(lien="https://x.com/russia-strikes-kyiv")]))
        self.assertIsNone(actu.find_analysis(box, [row(lien="https://x.com/cuba", annonce="nouvelle imprévue : grande entreprise")]))
        self.assertIsNone(actu.find_analysis(box, [row(lien="https://x.com/cuba", date_utc=(NOW - timedelta(days=3)).isoformat())]))
        self.assertIsNotNone(actu.find_analysis([box[0] | {"lien": "https://ec.europa.eu/commission/presscorner/detail/fr/ip_1"}],
                                                [row(lien="https://ec.europa.eu/commission/presscorner/detail/en/ip_1", annonce="nouvelle imprévue : autre")]))


    def test_official_sources_are_read_once_an_hour(self):
        job = mock.Mock(return_value=[item("L'inflation ralentit", 24 * 10, source="Insee") | {"themes": ["Économie française"]}])
        with mock.patch.object(actu, "read", return_value=[]), mock.patch.object(actu, "sec_results", return_value=[]), mock.patch.object(actu, "HOURLY_JOBS", (("Insee", job),)):
            first = actu.build(None, now=NOW)
            again = actu.build(first, now=NOW + timedelta(minutes=5))
            actu.build(again, now=NOW + timedelta(minutes=60))
        self.assertEqual(job.call_count, 2)
        self.assertEqual(len(again["cases"]), 1)  # gardé plus de 7 jours : source officielle
        self.assertEqual(again["cases"][0]["rubriques"], ["economie", "france"])

    def test_official_items(self):
        self.assertEqual(actu.french_day("Publié le 1er décembre 2026"), datetime(2026, 12, 1, 11, tzinfo=timezone.utc))
        self.assertIsNone(actu.french_day("sans date"))
        ok = actu.official("X", "Titre", "http://x.fr/a", NOW, "Rapports publics", NOW, day_only=True)
        self.assertEqual((ok[0]["lien"], ok[0]["jour"]), ("https://x.fr/a", True))
        self.assertEqual(actu.official("X", "Titre", "https://x.fr/a", NOW - timedelta(days=16), "Rapports publics", NOW), [])

    def test_company_news_without_share_declarations(self):
        row = lambda firm, title: {"identificationsociete_iso_nom_soc": firm, "informationdeposee_inf_tit_inf": title, "uin_dat_amf": NOW.isoformat(), "url_de_recuperation": "https://x.fr/a.pdf"}
        answer = mock.Mock()
        answer.json.return_value = {"results": [row("AIRBUS SE", "Résultats annuels 2026"), row("AIRBUS SE", "Déclaration de rachats d'actions"), row("PETITE SA", "Résultats annuels")]}
        with mock.patch.object(actu, "fetch", return_value=answer):
            got = actu.companies(NOW)
        self.assertEqual([(i["titre"], i["themes"]) for i in got], [("Airbus : Résultats annuels 2026", ["Résultats d'entreprises"])])

    def test_pass_reads_news_every_five_minutes_and_never_waits_long(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(passage_github.etat, "BASE", Path(tmp)), redirect_stdout(out), \
                mock.patch.object(passage_github.subprocess, "run") as run:
            run.return_value.returncode = 0
            passage_github.news_page(NOW)
            (Path(tmp) / "data").mkdir()
            path = Path(tmp) / "data/actualite.json"
            path.write_text(json.dumps({"releve_utc": (NOW - timedelta(minutes=2)).isoformat()}))
            passage_github.news_page(NOW)
            self.assertEqual(run.call_count, 1)  # lu il y a 2 minutes : on attend
            path.write_text(json.dumps({"releve_utc": (NOW - timedelta(minutes=5)).isoformat()}))
            passage_github.news_page(NOW)
            self.assertEqual(run.call_count, 2)
            self.assertLessEqual(run.call_args.kwargs["timeout"], 45)
            run.side_effect = subprocess.TimeoutExpired("actu.py", 45)
            passage_github.news_page(NOW)  # une source bloquée n'arrête pas le passage
        self.assertIn("en échec", out.getvalue())

    def test_news_file_is_kept_between_passes(self):
        self.assertIn("data/actualite.json", etat.FILES)
        self.assertIn("actualite.json", etat.PUBLIC)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(actu, "build", return_value={"cases": []}):
            actu.write(path=Path(tmp) / "data/actualite.json")
            self.assertEqual([f.name for f in (Path(tmp) / "data").iterdir()], ["actualite.json"])


if __name__ == "__main__":
    unittest.main()
