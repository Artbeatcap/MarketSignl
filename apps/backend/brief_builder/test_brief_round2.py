#!/usr/bin/env python3
"""Round 2 brief checks: move words, lead story, levels, status. No live API."""

from __future__ import annotations

import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import brief_clock
import brief_gates
import lead_story
import move_words


def article(title, tickers, keywords, published="2026-12-03T15:00:00Z", url=None, description=""):
    return SimpleNamespace(
        title=title,
        description=description,
        url=url or f"https://example.com/{abs(hash(title))}",
        published_utc=published,
        tickers=tickers,
        keywords=keywords,
        publisher="test",
    )


class MoveWordsTest(unittest.TestCase):
    def test_rose_beside_a_negative_move_is_blocked_then_repaired(self):
        moves = {"SPY": -1.50}
        issues = move_words.find("$SPY rose 1.50% Friday.", moves)
        self.assertEqual(issues[0]["code"], move_words.CODE)
        fixed, counts = move_words.repair("$SPY rose \u22121.50% Friday.", moves)
        self.assertEqual(fixed, "$SPY fell 1.50% Friday.")
        self.assertEqual(counts[move_words.CODE], 1)
        self.assertEqual(move_words.find(fixed, moves), [])

    def test_a_percent_off_the_bars_is_pinned(self):
        fixed, counts = move_words.repair("$SPY fell 1.50% Thursday.", {"SPY": 0.04})
        self.assertEqual(fixed, "$SPY rose 0.04% Thursday.")
        self.assertEqual(counts[move_words.PIN_CODE], 1)

    def test_a_beat_on_a_drop_is_not_a_plain_beat(self):
        self.assertTrue(move_words.card_contradicts("$MDB fell 4.01% Thursday. Headline: MongoDB beats Q3 estimates", -4.01))
        text = move_words.card_reason("MDB", -4.01, "Thursday")
        self.assertEqual(text, "Reported results; shares fell 4.01%. No confirmed reason for the drop in our feed.")
        guided = move_words.card_reason("MDB", -4.01, "Thursday", "The company expects full-year revenue below estimates.")
        self.assertEqual(guided, "$MDB fell 4.01% Thursday. Guidance: The company expects full-year revenue below estimates.")

    def test_dec3_mdb_above_consensus_on_a_19_percent_drop_is_not_a_plain_beat(self):
        why = "$MDB fell 19.38% Wednesday. Catalyst: MongoDB reported non-GAAP EPS of $1.68, 5% above consensus."
        self.assertTrue(move_words.card_contradicts(why, -19.38))
        description = (
            "Revenue rose 24% to $781.7 million and adjusted EPS rose 27% to $1.68, both beating estimates, "
            "and the company raised its full-year outlook."
        )
        clause = move_words.guidance_sentence(description)
        self.assertEqual(clause, "The company raised its full-year outlook.")
        self.assertEqual(
            move_words.card_reason("MDB", -19.38, "Wednesday", clause),
            "$MDB fell 19.38% Wednesday. Guidance: The company raised its full-year outlook.",
        )

    def test_a_bare_fact_key_or_lowercase_index_ticker_fails_validation(self):
        from brief_enrich import _problems

        slot = {"allowed_tickers": ["SPY", "QQQ"], "cites": ["SPY.prior_pct"]}
        self.assertIn("bare_placeholder", _problems("SPY closed nearly flat, edging down SPY.prior_pct.", slot))
        self.assertIn("ticker_case", _problems("Spy was little changed and qqq slipped.", slot))
        self.assertNotIn("bare_placeholder", _problems("U.S. stocks were flat, $SPY {{SPY.prior_pct}}.", slot))

    def test_futures_talk_without_a_premarket_fact_is_a_window_mismatch(self):
        from brief_enrich import _problems

        slot = {"allowed_tickers": ["SPY"], "cites": ["weekday.prior"]}
        self.assertIn("window_mismatch", _problems("Futures are pointing to a cautious open after a rough Friday.", slot))

    def test_a_signed_fact_after_a_direction_word_loses_its_sign(self):
        from brief_enrich import _fill

        self.assertEqual(
            _fill("SPY closed down {{SPY.prior_pct}}; IWM up {{IWM.prior_pct}}.", {"SPY.prior_pct": "-1.50%", "IWM.prior_pct": "+0.20%"}),
            "SPY closed down 1.50%; IWM up 0.20%.",
        )
        self.assertEqual(
            _fill("QQQ shed {{Q}}, IWM off just {{I}}.", {"Q": "-2.64%", "I": "-0.33%"}),
            "QQQ shed 2.64%, IWM off just 0.33%.",
        )

    def test_a_trailing_parenthetical_tail_is_cut_from_the_lead_title(self):
        self.assertEqual(
            lead_story.clean_title("Why Nvidia, Oracle, AMD All Getting Clobbered Today (And What It Means for Investors)"),
            "Why Nvidia, Oracle, AMD All Getting Clobbered Today",
        )


class LeadStoryTest(unittest.TestCase):
    def _run(self, moves, articles, baseline=()):
        window_start = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)

        def fetch(ticker, start, end):
            return (list(articles) if start == window_start else list(baseline)), {}

        return lead_story.find_lead_story(
            session="2026-12-03",
            window_start_utc=window_start,
            cutoff_utc=datetime(2026, 12, 4, 14, 30, tzinfo=timezone.utc),
            baseline_start_utc=datetime(2026, 11, 25, 21, 0, tzinfo=timezone.utc),
            weekday="Thursday",
            moves=moves,
            seed_tickers=[],
            fetch=fetch,
            eligible=lambda t: True,
        )

    def test_flat_spy_plus_an_asset_etf_down_12_on_8b_sets_the_lead_story(self):
        moves = {
            "SPY": {"pct": 0.04, "dv": 40e9, "close": 730.0},
            "IBIT": {"pct": -12.01, "dv": 8.0e9, "close": 30.0},
        }
        articles = [
            article("Bitcoin Plunges After NSA Encryption Warning", ["IBIT"], ["bitcoin", "encryption warning", "quantum computing"]),
            article("Bitcoin Falls Toward $50,000 on Quantum Encryption Fears", ["IBIT"], ["bitcoin", "encryption warning", "quantum computing"]),
            article("Crypto Sell-Off Deepens as Encryption Warning Spreads", ["IBIT"], ["encryption warning", "quantum computing"]),
        ]
        result = self._run(moves, articles)
        lead = result["lead"]
        self.assertIsNotNone(lead, result["clusters"])
        self.assertEqual(lead["named"], ["IBIT"])
        self.assertIn("$IBIT fell 12.01%", lead["sentence"])
        self.assertTrue(lead["sentence"].startswith("Lead story Thursday: "))

    def test_no_lead_story_below_the_thresholds(self):
        moves = {"IBIT": {"pct": -4.0, "dv": 8.0e9, "close": 30.0}}
        articles = [
            article("Bitcoin Slips on Encryption Warning", ["IBIT"], ["bitcoin", "encryption warning"]),
            article("Bitcoin Falls on Encryption Warning", ["IBIT"], ["bitcoin", "encryption warning"]),
            article("Encryption Warning Weighs on Bitcoin", ["IBIT"], ["bitcoin", "encryption warning"]),
        ]
        self.assertIsNone(self._run(moves, articles)["lead"])

    def test_dec7_a_question_title_is_not_the_lead_and_names_in_a_reporting_title_are_grouped(self):
        moves = {
            "ORCL": {"pct": -9.44, "dv": 6.0e9, "close": 180.0},
            "CRWV": {"pct": -12.23, "dv": 2.0e9, "close": 80.0},
            "NVDA": {"pct": -7.81, "dv": 40e9, "close": 160.0},
            "AMD": {"pct": -8.01, "dv": 9e9, "close": 200.0},
        }
        kw = ["openai", "sales target", "ai spending"]
        articles = [
            article("Is Broadcom Stock a Buy After OpenAI Reportedly Fell Short of Its Sales Target?", ["AVGO", "ORCL", "CRWV"], kw),
            article("Why Nvidia, Oracle, Micron, Intel, AMD, and Broadcom All Getting Clobbered Today", ["NVDA", "ORCL", "AMD"], kw),
            article("OpenAI Missed Its Sales Target, Report Says", ["ORCL", "CRWV"], kw),
        ]
        companies = {"NVDA": "NVIDIA Corp", "ORCL": "Oracle Corp", "AMD": "Advanced Micro Devices", "CRWV": "CoreWeave"}
        window_start = datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc)
        result = lead_story.find_lead_story(
            session="2026-12-04",
            window_start_utc=window_start,
            cutoff_utc=datetime(2026, 12, 7, 12, 30, tzinfo=timezone.utc),
            baseline_start_utc=datetime(2026, 11, 27, 21, 0, tzinfo=timezone.utc),
            weekday="Friday",
            moves=moves,
            seed_tickers=[],
            fetch=lambda t, s, e: ((list(articles) if s == window_start else []), {}),
            eligible=lambda t: True,
            company_of=lambda t: companies.get(t, ""),
        )
        lead = result["lead"]
        self.assertIsNotNone(lead, result["clusters"])
        self.assertFalse(lead["article_title"].endswith("?"))
        self.assertIn("NVDA", lead["group"])
        self.assertIn("AMD", lead["group"])

    def test_evergreen_titles_are_rejected_unless_they_name_a_brief_ticker(self):
        headlines = [
            {"headline": "Warren Buffett Recommends This for Retirees"},
            {"headline": "Should You Buy MongoDB After Earnings?"},
            {"headline": "3 Steps to a Better Portfolio"},
            {"headline": "Bitcoin Plunges After NSA Warning"},
        ]
        kept, dropped = brief_gates.drop_evergreen(headlines, ["MDB", "IBIT"], {"MDB": "MongoDB Inc."})
        self.assertEqual([h["headline"] for h in kept], ["Should You Buy MongoDB After Earnings?", "Bitcoin Plunges After NSA Warning"])
        self.assertEqual(len(dropped), 2)


class GatesTest(unittest.TestCase):
    LEAD = {
        "sentence": "Lead story Thursday: Bitcoin Plunges After NSA Encryption Warning; $IBIT fell 12.01% and $IONQ rose 20.32%.",
        "headline": "Bitcoin Plunges After NSA Encryption Warning",
        "article_title": "Bitcoin Plunges After NSA Encryption Warning",
        "url": "https://example.com/nsa",
        "summary": "",
        "named": ["IBIT", "IONQ"],
        "moves": {"IBIT": -12.01, "IONQ": 20.32},
        "group": ["IBIT", "IONQ"],
        "core": ["encryption", "quantum computing"],
    }

    def test_the_opening_states_the_index_then_the_lead_story_and_headline_one_is_the_lead(self):
        floor = {
            "sections": {"opening_bias": "Tech led the tape. $SPY rose 1.50% Thursday."},
            "movers": [
                {"ticker": "IBIT", "pct": "-12.01%", "why": "$IBIT fell 12.01% Thursday. No confirmed catalyst in our feed.", "window": "prior_session"},
                {"ticker": "IONQ", "pct": "+20.32%", "why": "$IONQ rose 20.32% Thursday.", "window": "prior_session"},
                {"ticker": "MDB", "pct": "-4.01%", "why": "$MDB fell 4.01% Thursday. Headline: MongoDB beats Q3", "window": "prior_session"},
            ],
            "headlines": [{"headline": "Warren Buffett Recommends This"}, {"headline": "MongoDB beats Q3"}],
        }
        index = "$SPY rose 0.04% Thursday, $QQQ rose 0.10% and $IWM fell 0.20%."
        result = brief_gates.apply(
            floor,
            moves={"SPY": 0.04, "QQQ": 0.10, "IWM": -0.20, "IBIT": -12.01, "IONQ": 20.32, "MDB": -4.01},
            lead=self.LEAD,
            index_sentence=index,
            weekday="Thursday",
            companies={"MDB": "MongoDB Inc."},
        )
        opening = floor["sections"]["opening_bias"]
        first_two = move_words.split_sentences(opening)[:2]
        self.assertEqual(first_two, [index, self.LEAD["sentence"]])
        self.assertEqual(floor["headlines"][0]["headline"], self.LEAD["article_title"])
        self.assertNotIn("Warren Buffett Recommends This", [h["headline"] for h in floor["headlines"]])
        cards = {m["ticker"]: m for m in floor["movers"]}
        self.assertEqual(cards["IBIT"]["groupTickers"], ["IBIT", "IONQ"])
        self.assertNotIn("IONQ", cards)
        self.assertEqual(cards["MDB"]["why"], "Reported results; shares fell 4.01%. No confirmed reason for the drop in our feed.")
        self.assertEqual(result["unrepaired"], [])
        self.assertFalse(re.search(r"20\d\d-\d\d-\d\d", floor["preheader"]))

    def test_a_no_catalyst_card_keeps_its_sentence(self):
        floor = {
            "sections": {"opening_bias": "$SPY rose 0.04% Thursday."},
            "movers": [{"ticker": "VSXY", "pct": "-28.32%", "why": "$VSXY fell 28.32% Thursday. No confirmed catalyst in our feed.", "window": "prior_session"}],
            "headlines": [],
        }
        brief_gates.apply(floor, moves={"SPY": 0.04, "VSXY": -28.32}, lead=None, index_sentence="$SPY rose 0.04% Thursday.", weekday="Thursday", companies={})
        self.assertTrue(floor["movers"][0]["why"].endswith("No confirmed catalyst in our feed."))

    def test_a_model_card_that_drops_the_no_catalyst_sentence_gets_it_back(self):
        floor = {
            "sections": {"opening_bias": "$SPY rose 0.04% Thursday."},
            "movers": [{"ticker": "MU", "pct": "+5.78%", "why": "Micron rallied sharply on Thursday.", "window": "prior_session"}],
            "headlines": [],
        }
        result = brief_gates.apply(
            floor,
            moves={"SPY": 0.04, "MU": 5.78},
            lead=None,
            index_sentence="$SPY rose 0.04% Thursday.",
            weekday="Thursday",
            companies={},
            no_catalyst=brief_gates.no_catalyst_tickers([{"ticker": "MU", "why": "No confirmed catalyst in our feed"}]),
        )
        self.assertEqual(floor["movers"][0]["why"], "$MU rose 5.78% Thursday. No confirmed catalyst in our feed.")
        self.assertEqual(result["repairs"].get("no_catalyst_restored"), 1)


class OpeningHeadTest(unittest.TestCase):
    def test_dec7_a_rewritten_opening_gets_index_lead_and_premarket_back_in_order(self):
        index = "$SPY fell 1.50% Friday, $QQQ fell 2.64% Friday and $IWM fell 0.33% Friday."
        lead = {
            "sentence": "Lead story Friday: Why Nvidia, Oracle, AMD All Getting Clobbered Today; $ORCL fell 9.44% and $CRWV fell 12.23%.",
            "named": ["ORCL", "CRWV"],
            "core": ["openai"],
            "headline": "Why Nvidia, Oracle, AMD All Getting Clobbered Today",
            "article_title": "Why Nvidia, Oracle, AMD All Getting Clobbered Today",
            "url": "https://example.com/lead",
            "moves": {"ORCL": -9.44, "CRWV": -12.23},
            "group": [],
        }
        premarket = "Premarket quotes: not yet available."
        floor = {
            "sections": {
                "opening_bias": lead["sentence"] + " SPY fell 1.50%, QQQ fell 2.64%, and IWM fell 0.33%. Contrast: chips led the losses."
            },
            "movers": [],
            "headlines": [],
        }
        result = brief_gates.apply(
            floor,
            moves={"SPY": -1.50, "QQQ": -2.64, "IWM": -0.33, "ORCL": -9.44, "CRWV": -12.23},
            lead=lead,
            index_sentence=index,
            weekday="Friday",
            companies={},
            premarket_sentence=premarket,
        )
        self.assertEqual(
            floor["sections"]["opening_bias"],
            f"{index} {lead['sentence']} {premarket} Contrast: chips led the losses.",
        )
        self.assertEqual(floor["opening_head"], [index, lead["sentence"], premarket])
        self.assertEqual(result["unrepaired"], [])


class OvernightHeadlineTest(unittest.TestCase):
    def test_dec3_after_close_earnings_article_reaches_the_0730_headlines(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from unittest import mock

        import catalyst_cluster

        floor = {
            "sections": {"opening_bias": "$SPY fell 0.03% Wednesday."},
            "movers": [{"ticker": "MDB", "companyName": "MongoDB, Inc.", "pct": "-19.38%", "why": "x", "window": "prior_session"}],
            "headlines": [
                {"headline": "MongoDB (MDB) Q3 Earnings Beat", "url": "https://example.com/mdb", "published_utc": "2026-12-02T21:30:00Z"},
                {"headline": "MongoDB after tomorrow", "url": "https://example.com/late", "published_utc": "2026-12-03T13:00:00Z"},
            ],
        }
        with mock.patch.object(catalyst_cluster, "_top25", return_value=[]):
            catalyst_cluster.finalize_brief(floor, datetime(2026, 12, 3, 7, 30, tzinfo=ZoneInfo("America/New_York")))
        self.assertEqual([h["headline"] for h in floor["headlines"]], ["MongoDB (MDB) Q3 Earnings Beat"])


class FullCardTest(unittest.TestCase):
    def test_a_model_card_without_the_move_falls_back_to_the_skeleton_card(self):
        from brief_full import _map_full

        skeleton_card = "$SNOW fell 5.07% Thursday. Headline: Snowflake missed Q3 estimates."
        built = {
            "sections": {"opening_bias": "$SPY rose 0.04% Thursday."},
            "cards": [{"ticker": "SNOW", "text": skeleton_card}],
            "fact_values": {"SNOW.prior_pct": "-5.07%"},
            "headlines": [],
            "tape": [],
            "tape_caption": "",
            "pins": [],
        }
        written = [{"id": "mover:SNOW", "kind": "mover", "source": "model", "sentences": [{"text": "Snowflake fell sharply on Thursday."}]}]
        out = _map_full({"movers": [{"ticker": "SNOW"}], "as_of": "2026-12-04"}, built, [{"id": "mover:SNOW"}], written)
        self.assertEqual(out["movers"][0]["why"], skeleton_card)
        self.assertEqual(out["assembly"], "skeleton")


class LevelsTest(unittest.TestCase):
    def test_dec3_premarket_below_every_daily_pivot_is_not_stale(self):
        from daily_brief_v2 import pivot_candidates, place_levels

        piv = {
            "daily_supports": [736.64, 734.41],
            "daily_resistances": [741.36, 743.85],
            "weekly_supports": [726.10, 719.80],
            "weekly_resistances": [745.20, 752.00],
        }
        placed = place_levels(pivot_candidates(piv), 729.78)
        self.assertIsNotNone(placed["support"])
        self.assertLess(placed["support"], 729.78)
        self.assertGreater(placed["resistance"], 729.78)


class ClockTest(unittest.TestCase):
    def tearDown(self):
        brief_clock.reset()

    def test_a_replay_is_test_mode_and_cuts_news_at_930(self):
        brief_clock.set_clock("2026-12-04", "2026-12-04T21:30:00-05:00", test=True)
        self.assertTrue(brief_clock.is_test())
        self.assertFalse(brief_clock.is_live())
        self.assertEqual(brief_clock.news_cutoff().strftime("%H:%M"), "09:30")
        self.assertEqual(brief_clock.prior_session(), "2026-12-03")

    def test_monday_prior_session_is_friday(self):
        brief_clock.set_clock("2026-12-07", "2026-12-07T07:30:00-05:00", test=True)
        self.assertEqual(brief_clock.prior_session(), "2026-12-04")


class StatusTest(unittest.TestCase):
    def test_zero_model_sections_is_partial(self):
        from brief_full import _assembly_of, _loud_alert

        rows = [{"id": f"s{i}", "source": "skeleton", "reason": "below_target"} for i in range(28)]
        self.assertEqual(_assembly_of(rows), "skeleton")
        self.assertNotIn("pass", _loud_alert("Friday, December 4, 2026", rows).lower())


if __name__ == "__main__":
    unittest.main()
