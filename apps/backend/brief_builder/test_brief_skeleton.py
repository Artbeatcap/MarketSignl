"""Skeleton facts, catalyst titles, and enrichment drops. Run: python test_brief_skeleton.py"""

from __future__ import annotations

import json
import unittest

from brief_enrich import _problems, enrich_slot, enrich_slots
from brief_facts import is_earnings_title, pick_after_hours, title_qualifies
from brief_skeleton import assemble, build_skeleton

NVDA_EARNINGS = "NVIDIA Reports Positive Surprises in Q3"
CRM_TITLE = "Stock Market Today, Nov. 17: Stocks Slide on AI Chip and Tech Pressures, Salesforce Plummets 9%"
RESIGNATION = "Jensen Huang Resigns from NVIDIA, Shares -10%"


def _bars(pairs):
    return [{"date": day, "close": close} for day, close in pairs]


def tuesday_bars():
    """Closes through Tuesday Nov 17. asOf Wednesday uses Tuesday over Monday."""
    return {
        "SPY": _bars([("2026-11-16", 739.95), ("2026-11-17", 732.44)]),
        "QQQ": _bars([("2026-11-16", 661.75), ("2026-11-17", 656.95)]),
        "IWM": _bars([("2026-11-16", 272.94), ("2026-11-17", 269.05)]),
        "CRM": _bars([("2026-11-16", 100.0), ("2026-11-17", 90.55)]),
        "BILL": _bars([("2026-11-16", 100.0), ("2026-11-17", 112.58)]),
        "MSFT": _bars([("2026-11-16", 100.0), ("2026-11-17", 97.73)]),
    }


def wednesday_night():
    return {
        "as_of": "2026-11-18",
        "date_label": "Wednesday, November 18, 2026",
        "bars": tuesday_bars(),
        "quotes": [
            {"symbol": "SPY", "pct": -1.01, "price": 732.44, "quoted_at": "2026-11-17T21:52:00-05:00"},
            {"symbol": "QQQ", "pct": 0.63, "price": 665.93, "quoted_at": "2026-11-17T21:52:00-05:00"},
            {"symbol": "IWM", "pct": -1.43, "price": 269.05, "quoted_at": "2026-11-17T21:52:00-05:00"},
        ],
        "tape": [
            {"symbol": "SPY", "prior_pct": -0.36},
            {"symbol": "QQQ", "prior_pct": -0.41},
        ],
        "movers": [
            {"ticker": "CRM", "pct": "-9.45", "companyName": "Salesforce", "catalyst_checked": True, "catalystTitle": CRM_TITLE, "catalyst_is_label": False, "no_catalyst": False},
            {"ticker": "BILL", "pct": "+12.58", "companyName": "BILL Holdings", "why": ""},
            {"ticker": "MSFT", "pct": "-2.27", "companyName": "Microsoft", "why": ""},
        ],
        "articles": [
            {
                "ticker": "NVDA",
                "company": "Nvidia",
                "title": NVDA_EARNINGS,
                "tickers": ["NVDA"],
                "published_utc": "2026-11-17T21:54:00Z",
            },
            {
                "ticker": "CRM",
                "company": "Salesforce",
                "title": CRM_TITLE,
                "tickers": ["CRM"] + [f"T{i}" for i in range(15)],
                "published_utc": "2026-11-17T22:23:56Z",
            },
            {
                "ticker": "BILL",
                "company": "BILL",
                "title": "Earnings Estimates Moving Higher for BILL Holdings (BILL): Time to Buy?",
                "tickers": ["BILL"],
                "published_utc": "2026-11-17T16:20:02Z",
            },
        ],
        "weights": [
            {"ticker": "NVDA", "weight": 7.5},
            {"ticker": "MSFT", "weight": 6.4},
            {"ticker": "AAPL", "weight": 5.8},
            {"ticker": "CRM", "weight": 0.6},
        ],
        "sectors": [
            {"name": "Technology", "etf": "XLK", "pct": -1.2},
            {"name": "Utilities", "etf": "XLU", "pct": 0.4},
        ],
        "levels": {"spy": {"support": "735.41", "resistance": "747.16"}},
        "catalyst_bullets": [{"date": "Wed 8:30 AM ET", "event": "Housing starts"}],
        "headlines": [],
    }


def monday_bars():
    return {
        "SPY": _bars([("2026-11-13", 754.37), ("2026-11-16", 739.95)]),
        "QQQ": _bars([("2026-11-13", 679.89), ("2026-11-16", 661.75)]),
        "IWM": _bars([("2026-11-13", 277.54), ("2026-11-16", 272.94)]),
        "GOOGL": _bars([("2026-11-13", 100.0), ("2026-11-16", 95.93)]),
    }


def tuesday_morning():
    ctx = wednesday_night()
    ctx["as_of"] = "2026-11-17"
    ctx["date_label"] = "Tuesday, November 17, 2026"
    ctx["bars"] = monday_bars()
    ctx["quotes"] = [
        {"symbol": "SPY", "pct": 0.01, "price": 740.08, "quoted_at": "2026-11-17T07:15:00-05:00"},
        {"symbol": "QQQ", "pct": 0.37, "price": 664.26, "quoted_at": "2026-11-17T07:15:00-05:00"},
        {"symbol": "IWM", "pct": -0.34, "price": 271.95, "quoted_at": "2026-11-17T07:15:00-05:00"},
    ]
    ctx["movers"] = [
        {"ticker": "NVDA", "pct": "-4.12", "companyName": "Nvidia", "catalyst": "Nvidia reports earnings after the close."},
        {"ticker": "GOOGL", "pct": "-4.07", "companyName": "Alphabet", "catalyst": "Netflix is down on the year."},
        {"ticker": "SMMT", "pct": "-16.47", "catalyst": "Summit Stock Falls on FDA Rejection"},
    ]
    ctx["articles"] = []
    return ctx


class SkeletonTests(unittest.TestCase):
    def test_tuesday_morning_uses_monday_bars_not_the_fixture(self):
        built = build_skeleton(tuesday_morning())
        opening = built["sections"]["opening_bias"]
        self.assertIn("$SPY fell 1.91% Monday", opening)
        self.assertIn("$QQQ fell 2.67% Monday", opening)
        self.assertNotIn("0.36", opening)
        self.assertNotIn("0.41", opening)
        self.assertIn("Premarket as of 7:15 AM ET", opening)
        self.assertNotIn("futures-implied", opening.lower())
        self.assertNotIn("7:30", opening)
        googl = next(card for card in built["cards"] if card["ticker"] == "GOOGL")
        self.assertIn("No confirmed catalyst", googl["text"])
        self.assertNotIn("Netflix", googl["text"])
        self.assertTrue(built["pins"])

    def test_night_build_uses_tuesday_close_for_every_cell(self):
        built = build_skeleton(wednesday_night())
        opening = built["sections"]["opening_bias"]
        self.assertIn("$SPY fell 1.01% Tuesday", opening)
        self.assertIn("$QQQ fell 0.73% Tuesday", opening)
        self.assertIn("$IWM fell 1.43% Tuesday", opening)
        self.assertNotIn("0.63", opening)
        self.assertNotIn("futures-implied", opening.lower())
        self.assertNotIn("7:30", opening)
        self.assertEqual(built["tape_caption"], "Tuesday's close")
        pcts = {cell["symbol"]: cell["pct"] for cell in built["tape"]}
        self.assertEqual(pcts, {"SPY": -1.01, "QQQ": -0.73, "IWM": -1.43})
        self.assertIn(NVDA_EARNINGS, opening)
        self.assertIn("reported quarterly results after Tuesday's close", opening)
        crm = next(card for card in built["cards"] if card["ticker"] == "CRM")
        self.assertIn("Salesforce Plummets 9%", crm["text"])
        bill = next(card for card in built["cards"] if card["ticker"] == "BILL")
        self.assertIn("No confirmed catalyst", bill["text"])
        self.assertNotIn("The prior session was Tuesday.", opening)

    def test_premarket_morning_keeps_one_window(self):
        ctx = wednesday_night()
        ctx["quotes"] = [
            {"symbol": "SPY", "pct": 0.12, "price": 733.2, "quoted_at": "2026-11-18T07:15:00-05:00"},
            {"symbol": "QQQ", "pct": 0.20, "price": 658.2, "quoted_at": "2026-11-18T07:18:00-05:00"},
            {"symbol": "IWM", "pct": -0.05, "price": 268.9, "quoted_at": "2026-11-18T07:16:00-05:00"},
        ]
        built = build_skeleton(ctx)
        self.assertEqual(built["tape_caption"], "Premarket as of 7:18 AM ET")
        self.assertEqual([cell["pct"] for cell in built["tape"]], [0.12, 0.20, -0.05])
        self.assertIn("$SPY fell 1.01% Tuesday", built["sections"]["opening_bias"])

    def test_one_missing_timestamp_keeps_the_close(self):
        ctx = wednesday_night()
        ctx["quotes"][1]["quoted_at"] = None
        built = build_skeleton(ctx)
        self.assertEqual(built["tape_caption"], "Tuesday's close")
        self.assertNotIn("0.63", built["sections"]["opening_bias"])

    def test_title_rule(self):
        self.assertTrue(title_qualifies(CRM_TITLE, "CRM", "Salesforce", "down", 16))
        self.assertFalse(title_qualifies(
            "Earnings Estimates Moving Higher for BILL Holdings (BILL): Time to Buy?",
            "BILL", "BILL", "up", 1,
        ))
        self.assertTrue(title_qualifies(RESIGNATION, "NVDA", "Nvidia", "down", 1))
        bargain = (
            "Is Nvidia Stock's Trading at 10x Forward Earnings the Bargain of the Century "
            "or Dead Money Hiding in Plain Sight?"
        )
        self.assertFalse(is_earnings_title(bargain))
        self.assertFalse(title_qualifies(bargain, "NVDA", "Nvidia", "down", 1))
        self.assertTrue(is_earnings_title(NVDA_EARNINGS))
        after = pick_after_hours(
            wednesday_night()["articles"],
            wednesday_night()["weights"],
            session_close_utc="2026-11-17T21:00:00Z",
        )
        self.assertEqual(after["ticker"], "NVDA")
        self.assertTrue(after["earnings"])

    def test_sections_stay_when_the_model_is_absent(self):
        built = build_skeleton(wednesday_night())
        for key in ("opening_bias", "session_setup_html", "key_level_note", "todays_watch_html", "biggest_risk"):
            self.assertTrue(built["sections"][key].strip(), key)
        self.assertTrue(built["headlines"])
        result = assemble(wednesday_night(), model=None)
        self.assertIn("BRIEF pass", result["slack"])
        self.assertTrue(result["sections"]["opening_bias"])

    def test_netflix_sentence_is_dropped(self):
        slot = {
            "id": "mover_why:GOOGL",
            "allowed_tickers": ["GOOGL"],
            "allowed_names": ["google", "alphabet"],
            "has_catalyst": False,
            "facts": {"GOOGL.prior_pct": "-4.07%"},
            "values": {"GOOGL.prior_pct": "-4.07%"},
        }

        def model(_prompt: str) -> str:
            return json.dumps({"text": "Netflix fell after a growth scare.", "cites": []})

        result = enrich_slot(slot, model)
        self.assertFalse(result["kept"])
        self.assertIn("unknown_ticker", result["codes"])

    def test_prior_placeholder_with_this_morning_is_dropped(self):
        slot = {
            "id": "opening_why",
            "allowed_tickers": ["NVDA"],
            "allowed_names": ["nvidia"],
            "has_catalyst": True,
            "cites": ["NVDA.prior_pct"],
        }
        codes = _problems("$NVDA fell {{NVDA.prior_pct}} this morning after the report.", slot)
        self.assertIn("window_mismatch", codes)

    def test_literal_number_is_dropped(self):
        slot = {"id": "opening_why", "allowed_tickers": ["NVDA"], "allowed_names": ["nvidia"], "has_catalyst": True, "cites": ["NVDA.prior_pct"]}
        codes = _problems("Nvidia fell 4.34 after the report.", slot)
        self.assertIn("literal_number", codes)

    def test_timeouts_leave_sections(self):
        built = build_skeleton(wednesday_night())

        def model(_prompt: str) -> str:
            raise TimeoutError("slow")

        slots = [{"id": "opening_why", "allowed_tickers": ["SPY"], "allowed_names": [], "has_catalyst": False, "facts": {}}]
        results = enrich_slots(slots, model, budget_s=0.01)
        self.assertFalse(results[0]["kept"])
        self.assertTrue(built["sections"]["opening_bias"])

    def test_mover_prompt_has_one_ticker(self):
        seen = {}

        def model(prompt: str) -> str:
            seen["prompt"] = prompt
            return json.dumps({"text": "The move followed {{NVDA.catalyst}}.", "cites": ["NVDA.catalyst"]})

        slot = {
            "id": "mover_why:NVDA",
            "allowed_tickers": ["NVDA"],
            "allowed_names": ["nvidia"],
            "has_catalyst": True,
            "facts": {"NVDA.prior_pct": "-4.12%", "NVDA.catalyst": "earnings after the close"},
            "values": {"NVDA.catalyst": "earnings after the close"},
        }
        result = enrich_slot(slot, model)
        self.assertNotIn("GOOGL", seen["prompt"])
        self.assertNotIn("Netflix", seen["prompt"])
        self.assertTrue(result["kept"])


if __name__ == "__main__":
    unittest.main()
