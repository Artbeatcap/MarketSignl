"""Repair loop, fact check, and skeleton fallback. Run: python test_brief_full.py"""

from __future__ import annotations

import json
import unittest

from brief_enrich import _problems
from brief_facts import levels_for_session
from datetime import datetime

from brief_full import assemble_full, preview, retry_skeletons, run_brief, section_specs, write_section
from brief_skeleton import NY, build_skeleton, tally_drops
from test_brief_skeleton import wednesday_night


def _good(n, keys):
    return {
        "sentences": [
            {"text": f"Sentence {label} uses {{{{ {key} }}}}.".replace(" ", ""), "cites": [key]}
            for label, key in zip("abcd", keys)
        ][:n]
    }


class Overloaded(Exception):
    status_code = 529


def _section(kind, section_id, facts, names, tickers, *, catalyst=False, skeleton=None):
    return {
        "id": section_id,
        "kind": kind,
        "facts": facts,
        "allowed_tickers": tickers,
        "allowed_names": names,
        "has_catalyst": catalyst,
        "skeleton": skeleton or [f"{section_id} skeleton line."],
    }


class FullTests(unittest.TestCase):
    def test_wednesday_levels_sit_on_the_correct_side_of_tuesdays_close(self):
        bars = [{
            "date": "2026-11-17",
            "high": 739.76,
            "low": 727.00,
            "close": 732.44,
        }, {
            "date": "2026-11-16",
            "high": 749.82,
            "low": 738.07,
            "close": 739.95,
        }]
        placed = levels_for_session(bars, "2026-11-18", 732.44)
        self.assertEqual(placed["session"], "2026-11-17")
        self.assertLess(placed["support"], 732.44)
        self.assertLess(placed["support2"], 732.44)
        self.assertGreater(placed["resistance"], 732.44)
        self.assertGreater(placed["resistance2"], 732.44)
        self.assertNotEqual(placed["support"], 735.41)
    def test_drop_counter_counts_every_code(self):
        tally = tally_drops([
            {"id": "opening_why", "kept": False, "codes": ["unknown_ticker"]},
            {"id": "risk_read", "kept": False, "codes": ["window_mismatch", "ungrounded_cause"]},
        ])
        self.assertEqual(tally["modelDropped"], 2)
        self.assertEqual(tally["dropCodeHits"], 3)
        self.assertEqual(sum(tally["dropCodes"].values()), 3)

    def test_markets_and_prior_cite_are_not_false_drops(self):
        slot = {
            "allowed_tickers": ["SPY", "QQQ", "IWM", "NVDA"],
            "allowed_names": ["tuesday", "nvidia"],
            "has_catalyst": True,
            "cites": ["weekday.prior", "SPY.prior_pct"],
        }
        self.assertEqual(_problems("Markets sold off broadly {{weekday.prior}}.", slot), [])
        risk = {
            "allowed_tickers": ["SPY"],
            "allowed_names": ["tuesday"],
            "has_catalyst": False,
            "cites": ["SPY.S1", "weekday.prior"],
        }
        self.assertEqual(
            _problems("SPY closed at {{SPY.S1}} after {{weekday.prior}}.", risk),
            ["wrong_binding"],
        )
        self.assertIn(
            "wrong_binding",
            _problems("SPY closed the prior {{weekday.prior}} session at {{SPY.S1}}.", risk),
        )

    def test_wrong_window_is_repaired(self):
        section = _section(
            "opening", "opening",
            {"SPY.prior_pct": {"value": "-1.01%", "window": "Tuesday's close-to-close change"}, "NVDA.catalyst": "results", "SPY.S1": "735.41"},
            ["tuesday", "nvidia"], ["SPY", "QQQ", "NVDA"], catalyst=True,
        )

        def model(prompt: str) -> str:
            if "FACTCHECK" in prompt:
                return json.dumps({"claims": []})
            if "Rewrite only this sentence" in prompt:
                return json.dumps({"sentences": [{"text": "SPY moved {{SPY.prior_pct}}.", "cites": ["SPY.prior_pct"]}]})
            return json.dumps({"sentences": [
                {"text": "SPY moved {{SPY.prior_pct}} this morning.", "cites": ["SPY.prior_pct"]},
                {"text": "The story is {{NVDA.catalyst}}.", "cites": ["NVDA.catalyst"]},
                {"text": "The level is {{SPY.S1}}.", "cites": ["SPY.S1"]},
            ]})

        result = write_section(section, model, sleep=lambda _s: None)
        self.assertEqual(result["source"], "model after repair")
        self.assertNotIn("this morning", " ".join(row["text"] for row in result["sentences"]))

    def test_long_sentence_is_shortened(self):
        section = _section("mover", "mover:CRM", {"CRM.prior_pct": "-9.45%"}, ["salesforce"], ["CRM"], catalyst=True)
        long_text = " ".join(["word"] * 40) + " {{CRM.prior_pct}}"

        def model(prompt: str) -> str:
            if "FACTCHECK" in prompt:
                return json.dumps({"claims": []})
            if "shorten" in prompt or "Rewrite only this sentence" in prompt:
                return json.dumps({"sentences": [{"text": "CRM moved {{CRM.prior_pct}}.", "cites": ["CRM.prior_pct"]}]})
            return json.dumps({"sentences": [{"text": long_text, "cites": ["CRM.prior_pct"]}]})

        result = write_section(section, model, sleep=lambda _s: None)
        self.assertEqual(result["source"], "model after repair")
        self.assertLessEqual(len(result["sentences"][0]["text"].split()), 35)

    def test_salesforce_allowed_netflix_repaired(self):
        crm = _section("mover", "mover:CRM", {"CRM.prior_pct": "-9.45%"}, ["salesforce", "crm"], ["CRM"], catalyst=True)
        googl = _section("mover", "mover:GOOGL", {"GOOGL.prior_pct": "-4.07%"}, ["alphabet"], ["GOOGL"])

        def model(prompt: str) -> str:
            if "FACTCHECK" in prompt:
                return json.dumps({"claims": []})
            if "not this section" in prompt:
                return json.dumps({"sentences": [{"text": "GOOGL moved {{GOOGL.prior_pct}}.", "cites": ["GOOGL.prior_pct"]}]})
            if "CRM" in prompt:
                return json.dumps({"sentences": [{"text": "Salesforce moved {{CRM.prior_pct}}.", "cites": ["CRM.prior_pct"]}]})
            return json.dumps({"sentences": [{"text": "Netflix fell {{GOOGL.prior_pct}}.", "cites": ["GOOGL.prior_pct"]}]})

        kept = write_section(crm, model, sleep=lambda _s: None)
        self.assertIn("Salesforce", kept["sentences"][0]["text"])
        self.assertEqual(kept["source"], "model")
        fixed = write_section(googl, model, sleep=lambda _s: None)
        self.assertNotIn("Netflix", fixed["sentences"][0]["text"])
        self.assertNotEqual(fixed["source"], "skeleton")

    def test_literal_digit_is_repaired_into_a_placeholder(self):
        section = _section("mover", "mover:NVDA", {"NVDA.prior_pct": "-4.34%"}, ["nvidia"], ["NVDA"], catalyst=True)

        def model(prompt: str) -> str:
            if "FACTCHECK" in prompt:
                return json.dumps({"claims": []})
            if "Rewrite only this sentence" in prompt:
                return json.dumps({"sentences": [{"text": "NVDA moved {{NVDA.prior_pct}}.", "cites": ["NVDA.prior_pct"]}]})
            return json.dumps({"sentences": [{"text": "NVDA fell 4.34.", "cites": []}]})

        result = write_section(section, model, sleep=lambda _s: None)
        self.assertNotEqual(result["source"], "skeleton")
        self.assertIn("{{NVDA.prior_pct}}", result["sentences"][0]["text"])

    def test_overloaded_three_times_uses_the_fallback(self):
        section = _section("mover", "mover:MSFT", {"MSFT.prior_pct": "-2.27%"}, ["microsoft"], ["MSFT"])

        def primary(_prompt: str) -> str:
            raise Overloaded("overloaded")

        def backup(prompt: str) -> str:
            if "FACTCHECK" in prompt:
                return json.dumps({"claims": []})
            return json.dumps({"sentences": [{"text": "MSFT moved {{MSFT.prior_pct}}.", "cites": ["MSFT.prior_pct"]}]})

        result = write_section(section, primary, backup, sleep=lambda _s: None)
        self.assertEqual(result["source"], "model")
        self.assertEqual(result["calls"][0]["model"], "fallback")

    def test_total_failure_uses_skeleton_and_names_the_reason(self):
        sections = [
            _section(kind, kind, {}, [], ["SPY"], skeleton=[f"{kind} stays."])
            for kind in ("opening", "setup", "levels", "watch", "risk", "scenarios")
        ]

        def fail(_prompt: str) -> str:
            raise Overloaded("overloaded")

        result = run_brief(sections, fail, fail, sleep=lambda _s: None, budget_s=30, as_of="2026-11-18")
        self.assertEqual(result["brief_full"]["full"], 0)
        self.assertEqual(result["brief_full"]["skeleton"], 6)
        for row in result["sections"]:
            self.assertEqual(row["source"], "skeleton")
            self.assertTrue(row["sentences"])
            self.assertIn(row["id"], result["slack"])
            self.assertIn("skeleton:", result["slack"])

    def test_unsupported_claim_is_repaired(self):
        section = _section("mover", "mover:BILL", {"BILL.prior_pct": "+12.58%"}, ["bill"], ["BILL"])

        def model(prompt: str) -> str:
            if "FACTCHECK" in prompt:
                return json.dumps({"claims": [{"index": 0, "reason": "no catalyst"}]})
            if "do not support" in prompt:
                return json.dumps({"sentences": [{"text": "BILL moved {{BILL.prior_pct}}.", "cites": ["BILL.prior_pct"]}]})
            return json.dumps({"sentences": [{"text": "BILL moved {{BILL.prior_pct}}.", "cites": ["BILL.prior_pct"]}]})

        result = write_section(section, model, sleep=lambda _s: None)
        self.assertEqual(result["source"], "model after repair")
        self.assertIn("unsupported_claim", result["repairs"])

    def test_time_budget_keeps_finished_sections(self):
        ticks = iter([0, 0, 0, 100, 100])

        def now() -> float:
            return next(ticks)

        sections = [
            _section("mover", "mover:MSFT", {"MSFT.prior_pct": "-2.27%"}, ["microsoft"], ["MSFT"]),
            _section("mover", "mover:BILL", {"BILL.prior_pct": "+12.58%"}, ["bill"], ["BILL"]),
        ]

        def model(prompt: str) -> str:
            if "FACTCHECK" in prompt:
                return json.dumps({"claims": []})
            if "BILL" in prompt:
                return json.dumps({"sentences": [{"text": "BILL moved {{BILL.prior_pct}}.", "cites": ["BILL.prior_pct"]}]})
            return json.dumps({"sentences": [{"text": "MSFT moved {{MSFT.prior_pct}}.", "cites": ["MSFT.prior_pct"]}]})

        result = run_brief(sections, model, sleep=lambda _s: None, now=now, budget_s=50)
        self.assertEqual(result["sections"][0]["source"], "model")
        self.assertEqual(result["sections"][1]["source"], "skeleton")
        self.assertEqual(result["sections"][1]["reason"], "time_budget")

    def test_eight_ten_retry_replaces_only_a_passing_section(self):
        spec = [_section("mover", "mover:MSFT", {"MSFT.prior_pct": "-2.27%"}, ["microsoft"], ["MSFT"])]
        failed = run_brief(spec, lambda _p: (_ for _ in ()).throw(Overloaded()), lambda _p: (_ for _ in ()).throw(Overloaded()), sleep=lambda _s: None)

        def passing(prompt: str) -> str:
            if "FACTCHECK" in prompt:
                return json.dumps({"claims": []})
            return json.dumps({"sentences": [{"text": "MSFT moved {{MSFT.prior_pct}}.", "cites": ["MSFT.prior_pct"]}]})

        replaced = retry_skeletons(failed, spec, passing, sleep=lambda _s: None)
        self.assertEqual(replaced["sections"][0]["source"], "model")

        failed_again = run_brief(spec, lambda _p: (_ for _ in ()).throw(Overloaded()), lambda _p: (_ for _ in ()).throw(Overloaded()), sleep=lambda _s: None)
        still = retry_skeletons(failed_again, spec, lambda _p: (_ for _ in ()).throw(Overloaded()), lambda _p: (_ for _ in ()).throw(Overloaded()), sleep=lambda _s: None)
        self.assertEqual(still["sections"][0]["source"], "skeleton")
        self.assertTrue(preview(still["sections"], still["brief_full"]))


AFTERNOON = datetime(2026, 12, 4, 9, 0, tzinfo=NY)
_LABELS = ["First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh"]


def _passing(prompt: str) -> str:
    if "FACTCHECK" in prompt:
        return json.dumps({"claims": []})
    body = json.loads(prompt)
    target = body.get("target") or {"min": 1}
    facts = list((body.get("facts") or {}).keys())
    key = facts[0] if facts else ""
    count = int(target.get("min") or 1)
    sentences = []
    for index in range(count):
        label = _LABELS[index]
        if key:
            text = f"{label} cites " + "{{" + key + "}}."
            sentences.append({"text": text, "cites": [key]})
        else:
            sentences.append({"text": f"{label} stays with the pack.", "cites": []})
    return json.dumps({"sentences": sentences})


def _fail_watch_risk(prompt: str) -> str:
    if "FACTCHECK" in prompt:
        return json.dumps({"claims": []})
    body = json.loads(prompt)
    if body.get("section") in ("watch", "risk"):
        raise RuntimeError("section_failed")
    return _passing(prompt)


class AssembleFullTests(unittest.TestCase):
    def test_specs_cover_every_target(self):
        ctx = wednesday_night()
        built = build_skeleton(ctx)
        specs = section_specs(ctx, built)
        kinds = {spec["kind"] for spec in specs}
        for kind in ("opening", "setup", "mover", "levels", "watch", "risk", "scenarios"):
            self.assertIn(kind, kinds)
        for spec in specs:
            self.assertTrue(spec["skeleton"], spec["id"])

    def test_passing_model_is_full(self):
        result = assemble_full(wednesday_night(), _passing, at=AFTERNOON, sleep=lambda _s: None)
        self.assertEqual(result["assembly"], "full")
        self.assertTrue(result["section_outcomes"])
        for row in result["section_outcomes"]:
            self.assertIn(row["outcome"], ("model", "model after repair"))
        self.assertNotIn("{{", result["sections"]["opening_bias"])
        self.assertIn("<p>", result["sections"]["session_setup_html"])
        self.assertTrue(result["sections"]["todays_watch_html"])
        self.assertTrue(result["scenarios"])

    def test_watch_and_risk_fallback_is_partial_and_still_renders(self):
        result = assemble_full(wednesday_night(), _fail_watch_risk, at=AFTERNOON, sleep=lambda _s: None)
        self.assertEqual(result["assembly"], "partial")
        note = result["alerts"][-1]
        self.assertTrue(note.startswith("BRIEF PARTIAL"))
        self.assertIn("watch (", note)
        self.assertIn("risk (", note)
        self.assertIn("RuntimeError", note)
        for key in ("opening_bias", "session_setup_html", "key_level_note", "todays_watch_html", "biggest_risk"):
            self.assertTrue(str(result["sections"][key]).strip(), key)
        self.assertTrue(result["movers"])

    def test_missing_model_raises_and_alerts(self):
        alerts = []
        with self.assertRaises(RuntimeError) as caught:
            assemble_full(wednesday_night(), None, alert=alerts.append)
        self.assertIn("BRIEF MODEL MISSING", str(caught.exception))
        self.assertIn("BRIEF MODEL MISSING", alerts[0])
        self.assertNotIn("sections", alerts[0])


if __name__ == "__main__":
    unittest.main()
