"""The model writes each section. The skeleton is used only when repair fails."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable, Dict, List, Optional

from datetime import datetime

from brief_enrich import _fill, _parse_json, _problems
from brief_skeleton import NO_CATALYST, NY, build_skeleton
from brief_spec import CODE_WORDS, TARGETS

RETRY_STATUSES = {429, 500, 502, 503, 529}
BUDGET_S = 12 * 60


def _plain(code: str) -> str:
    return CODE_WORDS.get(code, code.replace("_", " "))


def _sentences_of(raw: str) -> List[Dict[str, Any]]:
    parsed = _parse_json(raw)
    if not parsed:
        return []
    rows = parsed.get("sentences")
    if not isinstance(rows, list):
        text = parsed.get("text")
        if text:
            return [{"text": str(text), "cites": list(parsed.get("cites") or [])}]
        return []
    out = []
    for row in rows:
        if isinstance(row, dict) and str(row.get("text") or "").strip():
            out.append({"text": str(row["text"]).strip(), "cites": list(row.get("cites") or [])})
    return out


def _window_notes(facts: Dict[str, Any]) -> Dict[str, str]:
    notes = {}
    for key, value in facts.items():
        if isinstance(value, dict):
            notes[key] = str(value.get("window") or value.get("value") or "")
        elif key.endswith(".prior_pct") or key == "weekday.prior":
            notes[key] = "prior session close-to-close, not this morning"
        elif ".pre_" in key or key.endswith(".pre_pct"):
            notes[key] = "premarket quote on this morning's tape"
        else:
            notes[key] = "use this placeholder instead of a digit"
    return notes


def _values(facts: Dict[str, Any]) -> Dict[str, str]:
    values = {}
    for key, value in facts.items():
        if isinstance(value, dict):
            values[key] = str(value.get("value") or "")
        else:
            values[key] = str(value)
    return values


def _slot(section: Dict[str, Any], cites: List[str]) -> Dict[str, Any]:
    return {
        "allowed_tickers": section.get("allowed_tickers") or [],
        "allowed_names": section.get("allowed_names") or [],
        "has_catalyst": bool(section.get("has_catalyst")),
        "cites": cites,
    }


def _validate(section: Dict[str, Any], sentences: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    target = TARGETS[section["kind"]]
    marked = []
    for sentence in sentences:
        codes = _problems(sentence["text"], _slot(section, sentence.get("cites") or []))
        marked.append({**sentence, "codes": codes})
    count = len(marked)
    section_codes = []
    if count < target["min"]:
        section_codes.append("below_target")
    if count > target["max"]:
        section_codes.append("above_target")
    return marked, section_codes


def _prompt(section: Dict[str, Any], *, repair: Optional[Dict[str, Any]] = None, issues: Optional[List[str]] = None) -> str:
    facts = section.get("facts") or {}
    body = {
        "section": section["id"],
        "target": TARGETS[section["kind"]],
        "allowed_tickers": section.get("allowed_tickers") or [],
        "allowed_names": section.get("allowed_names") or [],
        "facts": _values(facts),
        "windows": _window_notes(facts),
        "instruction": (
            "Return JSON {\"sentences\": [{\"text\": \"...\", \"cites\": [\"SPY.prior_pct\"]}]}. "
            "Do not write a digit. Use the placeholders. Cite only keys in facts."
        ),
    }
    if repair:
        body["repair"] = {
            "sentence": repair["text"],
            "failure": _plain(repair["code"]),
            "instruction": "Rewrite only this sentence so it passes. Shorten it if it is too long.",
        }
    if issues:
        body["rewrite_section"] = issues
    return json.dumps(body)


def _fact_prompt(section: Dict[str, Any], sentences: List[Dict[str, Any]]) -> str:
    filled = [_fill(row["text"], _values(section.get("facts") or {})) for row in sentences]
    return json.dumps({
        "task": "FACTCHECK",
        "facts": _values(section.get("facts") or {}),
        "sentences": filled,
        "instruction": "Return JSON {\"claims\": [{\"index\": 0, \"reason\": \"...\"}]} for claims the facts do not support. Return {\"claims\": []} when every claim is supported.",
    })


def _status_of(exc: Exception) -> Optional[int]:
    status = getattr(exc, "status_code", None)
    if status in RETRY_STATUSES:
        return int(status)
    if "overloaded" in str(exc).lower() or "529" in str(exc):
        return 529
    return None


def call_model(primary: Callable[[str], str], backup: Optional[Callable[[str], str]], prompt: str, *, sleep=time.sleep) -> Dict[str, Any]:
    """Three tries on 429, 5xx and overloaded, then the fallback model."""
    delay = 0.01
    last = "model_error"
    for _attempt in range(3):
        try:
            return {"text": primary(prompt), "model": "primary", "error": ""}
        except Exception as exc:
            status = _status_of(exc)
            if status is None:
                return {"text": "", "model": "primary", "error": type(exc).__name__}
            last = f"http_{status}"
            sleep(delay)
            delay *= 2
    if backup is None:
        return {"text": "", "model": "primary", "error": last}
    try:
        return {"text": backup(prompt), "model": "fallback", "error": ""}
    except Exception as exc:
        return {"text": "", "model": "fallback", "error": type(exc).__name__}


def _ask(section, primary, backup, prompt, calls, sleep) -> List[Dict[str, Any]]:
    result = call_model(primary, backup, prompt, sleep=sleep)
    calls.append({"section": section["id"], "model": result["model"], "error": result["error"], "prompt": prompt, "raw": result["text"]})
    return _sentences_of(result["text"]) if result["text"] else []


def write_section(
    section: Dict[str, Any],
    primary: Callable[[str], str],
    backup: Optional[Callable[[str], str]] = None,
    *,
    sleep=time.sleep,
    now=time.monotonic,
    deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """Generate, repair twice, regenerate once, then the skeleton."""
    kind = section["kind"]
    skeleton = list(section.get("skeleton") or [])
    calls: List[Dict[str, Any]] = []

    def out_of_time() -> bool:
        return deadline is not None and now() > deadline

    def skeleton_result(reason: str) -> Dict[str, Any]:
        return {
            "id": section["id"],
            "kind": kind,
            "source": "skeleton",
            "reason": reason,
            "sentences": [{"text": line, "cites": [], "source": "skeleton"} for line in skeleton],
            "calls": calls,
            "repairs": [],
        }

    if out_of_time():
        return skeleton_result("time_budget")

    sentences = _ask(section, primary, backup, _prompt(section), calls, sleep)
    if not sentences and calls and calls[-1]["error"]:
        return skeleton_result(calls[-1]["error"] or "model_error")

    repairs: List[str] = []

    def repair_failing(rows: List[Dict[str, Any]], section_codes: List[str]) -> List[Dict[str, Any]]:
        updated = list(rows)
        for index, row in enumerate(list(updated)):
            if not row.get("codes"):
                continue
            code = row["codes"][0]
            repaired = _ask(
                section, primary, backup,
                _prompt(section, repair={"text": row["text"], "code": code}),
                calls, sleep,
            )
            repairs.append(code)
            if repaired:
                updated[index] = repaired[0]
        if section_codes and len(updated) > TARGETS[kind]["max"]:
            updated = updated[: TARGETS[kind]["max"]]
        return updated

    marked, section_codes = _validate(section, sentences)
    if any(row["codes"] for row in marked) or section_codes:
        marked = repair_failing(marked, section_codes)
        marked, section_codes = _validate(section, marked)
    if any(row["codes"] for row in marked) or section_codes:
        marked = repair_failing(marked, section_codes)
        marked, section_codes = _validate(section, marked)
    if any(row["codes"] for row in marked) or section_codes:
        issues = [_plain(code) for row in marked for code in row["codes"]] + [_plain(code) for code in section_codes]
        regenerated = _ask(section, primary, backup, _prompt(section, issues=issues), calls, sleep)
        if regenerated:
            marked, section_codes = _validate(section, regenerated)
        else:
            marked, section_codes = [], ["empty"]

    # Drop sentences that still fail. The section falls back only if it is then too short.
    kept = [row for row in marked if not row.get("codes")]
    if section_codes or len(kept) < TARGETS[kind]["min"]:
        reason = ",".join(section_codes or ["below_target"])
        failed = [code for row in marked for code in row.get("codes") or []]
        if failed:
            reason = ",".join(dict.fromkeys(failed + section_codes))
        return skeleton_result(reason or "repair_failed")

    # Independent fact check. A flag goes back through repair. The checker does not skeleton the section.
    if not out_of_time():
        checked = call_model(primary, backup, _fact_prompt(section, kept), sleep=sleep)
        calls.append({"section": section["id"], "model": checked["model"], "error": checked["error"], "prompt": "FACTCHECK", "raw": checked["text"]})
        parsed = _parse_json(checked["text"] or "") or {}
        claims = parsed.get("claims") if isinstance(parsed.get("claims"), list) else []
        for claim in claims:
            try:
                index = int(claim.get("index"))
            except (TypeError, ValueError):
                continue
            if not 0 <= index < len(kept):
                continue
            repairs.append("unsupported_claim")
            repaired = _ask(
                section, primary, backup,
                _prompt(section, repair={"text": kept[index]["text"], "code": "unsupported_claim"}),
                calls, sleep,
            )
            if repaired:
                new_codes = _problems(repaired[0]["text"], _slot(section, repaired[0].get("cites") or []))
                if not new_codes:
                    kept[index] = repaired[0]

    source = "model after repair" if repairs else "model"
    return {
        "id": section["id"],
        "kind": kind,
        "source": source,
        "reason": "",
        "sentences": [{**row, "source": "model"} for row in kept],
        "calls": calls,
        "repairs": repairs,
    }


def run_brief(
    sections: List[Dict[str, Any]],
    primary: Callable[[str], str],
    backup: Optional[Callable[[str], str]] = None,
    *,
    budget_s: float = BUDGET_S,
    sleep=time.sleep,
    now=time.monotonic,
    as_of: str = "",
) -> Dict[str, Any]:
    started = now()
    deadline = started + budget_s
    written = []
    for section in sections:
        if now() > deadline:
            written.append({
                "id": section["id"],
                "kind": section["kind"],
                "source": "skeleton",
                "reason": "time_budget",
                "sentences": [{"text": line, "cites": [], "source": "skeleton"} for line in section.get("skeleton") or []],
                "calls": [],
                "repairs": [],
            })
            continue
        written.append(write_section(section, primary, backup, sleep=sleep, now=now, deadline=deadline))
    full = [row for row in written if row["source"] != "skeleton"]
    skeleton = [row for row in written if row["source"] == "skeleton"]
    reasons: Dict[str, int] = {}
    repair_codes: Dict[str, int] = {}
    calls = 0
    for row in written:
        calls += len(row["calls"])
        if row["source"] == "skeleton":
            reasons[row["reason"] or "unknown"] = reasons.get(row["reason"] or "unknown", 0) + 1
        for code in row["repairs"]:
            repair_codes[code] = repair_codes.get(code, 0) + 1
    log = {
        "event": "brief_full",
        "asOf": as_of,
        "sections": len(written),
        "full": len(full),
        "repaired": sum(1 for row in written if row["source"] == "model after repair"),
        "skeleton": len(skeleton),
        "skeletonReasons": reasons,
        "repairsByCode": repair_codes,
        "modelCalls": calls,
        "ms": int((time.monotonic() - started) * 1000),
    }
    return {"sections": written, "brief_full": log, "slack": preview(written, log)}


def preview(sections: List[Dict[str, Any]], log: Dict[str, Any]) -> str:
    opening = next((row for row in sections if row["kind"] == "opening"), None)
    lines = ["BRIEF PREVIEW"]
    if opening:
        lines.append(" ".join(sentence["text"] for sentence in opening["sentences"]))
    total = log.get("sections") or 0
    full = log.get("full") or 0
    rate = f"{full}/{total}"
    for row in sections:
        if row["source"] == "skeleton":
            lines.append(f"{row['id']}: skeleton: {row['reason']}")
        else:
            lines.append(f"{row['id']}: {row['source']}")
    lines.append(f"full rate {rate}")
    return "\n".join(lines)


def retry_skeletons(
    result: Dict[str, Any],
    sections: List[Dict[str, Any]],
    primary: Callable[[str], str],
    backup: Optional[Callable[[str], str]] = None,
    *,
    sleep=time.sleep,
) -> Dict[str, Any]:
    """8:10 retry. Replace a skeleton section only when the new one passes."""
    by_id = {row["id"]: row for row in result["sections"]}
    spec = {row["id"]: row for row in sections}
    for row in list(result["sections"]):
        if row["source"] != "skeleton":
            continue
        fresh = write_section(spec[row["id"]], primary, backup, sleep=sleep)
        if fresh["source"] != "skeleton":
            by_id[row["id"]] = fresh
    result["sections"] = [by_id[row["id"]] for row in result["sections"]]
    return result


def _fact_map(facts: Dict[str, Any]) -> Dict[str, str]:
    values = {}
    for key, value in facts.items():
        if isinstance(value, dict):
            values[key] = str(value.get("value") or "")
        else:
            values[key] = str(value)
    return values


def _cited_facts(built: Dict[str, Any], section: str) -> Dict[str, str]:
    values = built.get("fact_values") or {}
    keys: List[str] = []
    for row in built.get("sentences") or []:
        if row.get("section") == section:
            keys.extend(row.get("keys") or [])
    return {key: values[key] for key in keys if key in values}


def _skeleton_lines(built: Dict[str, Any], section: str) -> List[str]:
    return [str(row.get("text") or "").strip() for row in built.get("sentences") or [] if row.get("section") == section and str(row.get("text") or "").strip()]


def _scenario_lines(values: Dict[str, str]) -> List[str]:
    lines = []
    if values.get("SPY.S1"):
        lines.append(f"If $SPY holds {values['SPY.S1']}, first support is intact.")
    if values.get("SPY.R1"):
        lines.append(f"If $SPY clears {values['SPY.R1']}, first resistance is through.")
    if len(lines) < 2:
        lines.append("No second path was in the pack.")
    return lines


def section_specs(ctx: Dict[str, Any], built: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One run_brief spec per TARGETS kind. Facts are the keys the skeleton cites."""
    values = dict(built.get("fact_values") or {})
    weekday = str(built.get("weekday") or "")
    story = built.get("story") or {}
    story_ticker = str(story.get("ticker") or "")
    specs: List[Dict[str, Any]] = []

    opening_names = ["spy", "qqq", "iwm"]
    if weekday:
        opening_names.append(weekday.lower())
    opening_tickers = ["SPY", "QQQ", "IWM"]
    if story_ticker:
        opening_tickers.append(story_ticker)
        opening_names.append(story_ticker.lower())
        company = next((card.get("company") for card in built.get("cards") or [] if card.get("ticker") == story_ticker), "")
        if company:
            opening_names.append(str(company).lower())
    opening_facts = _cited_facts(built, "opening")
    if story.get("title") and story_ticker:
        opening_facts.setdefault(f"{story_ticker}.catalyst", str(story["title"]))
    lead = built.get("lead") or {}
    for ticker in lead.get("named") or []:
        if ticker not in opening_tickers:
            opening_tickers.append(ticker)
            opening_names.append(ticker.lower())
    for word in lead.get("core") or []:
        opening_names.append(str(word).lower())
    specs.append({
        "id": "opening",
        "kind": "opening",
        "facts": opening_facts,
        "allowed_tickers": opening_tickers,
        "allowed_names": opening_names,
        "has_catalyst": bool(story.get("title")),
        "skeleton": _skeleton_lines(built, "opening"),
    })

    setup_tickers = ["SPY", "QQQ", "IWM"]
    setup_names = [weekday.lower()] if weekday else []
    for row in ctx.get("sectors") or []:
        etf = str(row.get("etf") or "").upper()
        name = str(row.get("name") or "").strip()
        if etf:
            setup_tickers.append(etf)
            setup_names.append(etf.lower())
        if name:
            setup_names.append(name.lower())
    specs.append({
        "id": "setup",
        "kind": "setup",
        "facts": _cited_facts(built, "setup"),
        "allowed_tickers": setup_tickers,
        "allowed_names": setup_names,
        "has_catalyst": False,
        "skeleton": _skeleton_lines(built, "setup"),
    })

    for card in built.get("cards") or []:
        ticker = str(card.get("ticker") or "").upper()
        if not ticker:
            continue
        names = [ticker.lower()]
        if weekday:
            names.append(weekday.lower())
        if card.get("company"):
            names.append(str(card["company"]).lower())
        facts = _cited_facts(built, f"card:{ticker}")
        if "weekday.prior" in values:
            facts.setdefault("weekday.prior", values["weekday.prior"])
        specs.append({
            "id": f"mover:{ticker}",
            "kind": "mover",
            "facts": facts,
            "allowed_tickers": [ticker],
            "allowed_names": names,
            "has_catalyst": bool(card.get("has_catalyst")),
            "skeleton": _skeleton_lines(built, f"card:{ticker}") or [str(card.get("text") or "").strip()],
        })

    level_facts = _cited_facts(built, "levels")
    specs.append({
        "id": "levels",
        "kind": "levels",
        "facts": level_facts,
        "allowed_tickers": ["SPY"],
        "allowed_names": [weekday.lower()] if weekday else [],
        "has_catalyst": False,
        "skeleton": _skeleton_lines(built, "levels"),
    })

    watch_facts = _cited_facts(built, "watch")
    catalysts = list(ctx.get("catalyst_bullets") or [])
    if catalysts and catalysts[0].get("event"):
        watch_facts.setdefault("calendar", str(catalysts[0].get("event")))
    specs.append({
        "id": "watch",
        "kind": "watch",
        "facts": watch_facts,
        "allowed_tickers": ["SPY"],
        "allowed_names": [weekday.lower()] if weekday else [],
        "has_catalyst": bool(catalysts),
        "skeleton": _skeleton_lines(built, "watch"),
    })

    specs.append({
        "id": "risk",
        "kind": "risk",
        "facts": _cited_facts(built, "risk"),
        "allowed_tickers": ["SPY"],
        "allowed_names": [weekday.lower()] if weekday else [],
        "has_catalyst": False,
        "skeleton": _skeleton_lines(built, "risk"),
    })

    scenario_facts = {key: values[key] for key in ("SPY.S1", "SPY.R1", "weekday.prior") if key in values}
    specs.append({
        "id": "scenarios",
        "kind": "scenarios",
        "facts": scenario_facts,
        "allowed_tickers": ["SPY"],
        "allowed_names": [weekday.lower()] if weekday else [],
        "has_catalyst": False,
        "skeleton": _scenario_lines(values),
    })
    return [spec for spec in specs if spec["kind"] in TARGETS]


def _prose(row: Dict[str, Any], spec: Dict[str, Any]) -> List[str]:
    values = _fact_map(spec.get("facts") or {})
    lines = []
    for sentence in row.get("sentences") or []:
        text = str(sentence.get("text") or "").strip()
        if text:
            lines.append(_fill(text, values))
    return lines


def _two_paragraphs(lines: List[str]) -> str:
    cleaned = [line for line in lines if line.strip()]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return f"<p>{cleaned[0]}</p>"
    mid = (len(cleaned) + 1) // 2
    return f"<p>{' '.join(cleaned[:mid])}</p><p>{' '.join(cleaned[mid:])}</p>"


def _html_paragraphs(lines: List[str]) -> str:
    cleaned = [line for line in lines if line.strip()]
    return "".join(f"<p>{line}</p>" for line in cleaned)


def _before_815(at: Optional[datetime]) -> bool:
    moment = at or datetime.now(NY)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=NY)
    else:
        moment = moment.astimezone(NY)
    return moment.hour * 60 + moment.minute < 8 * 60 + 15


def _outcome(row: Dict[str, Any]) -> str:
    if row.get("source") == "skeleton":
        return f"skeleton: {row.get('reason') or 'unknown'}"
    return str(row.get("source") or "model")


def _assembly_of(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "skeleton"
    if all(row.get("source") == "skeleton" for row in rows):
        return "skeleton"
    if any(row.get("source") == "skeleton" for row in rows):
        return "partial"
    return "full"


def _loud_alert(date: str, rows: List[Dict[str, Any]]) -> str:
    written = sum(1 for row in rows if row.get("source") != "skeleton")
    total = len(rows)
    assembly = _assembly_of(rows)
    if assembly == "partial":
        fallen = ", ".join(
            f"{row['id']} ({row.get('reason') or 'unknown'})"
            for row in rows if row.get("source") == "skeleton"
        )
        return f"BRIEF PARTIAL {date}: {written}/{total} written; skeleton: {fallen}"
    reasons = ", ".join(f"{row['id']} {row.get('reason') or 'unknown'}" for row in rows)
    return f"BRIEF SKELETON ONLY {date}: {reasons}"


def _map_full(ctx: Dict[str, Any], built: Dict[str, Any], specs: List[Dict[str, Any]], written: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_id = {row["id"]: row for row in written}
    spec_by_id = {row["id"]: row for row in specs}
    sections = dict(built["sections"])

    def prose(section_id: str) -> List[str]:
        row = by_id.get(section_id)
        if not row:
            return []
        return _prose(row, spec_by_id.get(section_id) or {})

    opening = prose("opening")
    if opening:
        sections["opening_bias"] = " ".join(opening)
    setup = prose("setup")
    if setup:
        sections["session_setup_html"] = _two_paragraphs(setup)
    levels = prose("levels")
    if levels:
        sections["key_level_note"] = " ".join(levels)
    watch = prose("watch")
    if watch:
        sections["todays_watch_html"] = _html_paragraphs(watch)
    risk = prose("risk")
    if risk:
        sections["biggest_risk"] = " ".join(risk)

    card_text = {card["ticker"]: card["text"] for card in built.get("cards") or []}
    values = built.get("fact_values") or {}
    for row in written:
        if row.get("kind") != "mover":
            continue
        ticker = str(row["id"]).split(":", 1)[-1]
        lines = _prose(row, spec_by_id.get(row["id"]) or {})
        if not lines:
            continue
        text = " ".join(lines)
        pct = str(values.get(f"{ticker}.prior_pct") or "").lstrip("+-")
        if f"${ticker}" not in text or (pct and pct not in text):
            row["source"], row["reason"] = "skeleton", "card_missing_move"
            continue
        skeleton = card_text.get(ticker, "")
        if NO_CATALYST in skeleton and NO_CATALYST not in text:
            text = f"{text} {NO_CATALYST}"
        card_text[ticker] = text
    movers_out = []
    for mover in ctx.get("movers") or []:
        ticker = str(mover.get("ticker") or "").upper()
        nxt = dict(mover)
        if ticker in card_text:
            nxt["why"] = card_text[ticker]
            pct = values.get(f"{ticker}.prior_pct")
            if pct:
                nxt["pct"] = pct
                nxt["dir"] = "down" if str(pct).startswith("-") else "up"
        movers_out.append(nxt)

    scenario_lines = prose("scenarios")
    scenarios = [{"name": f"Path {index + 1}", "condition": line} for index, line in enumerate(scenario_lines)]
    outcomes = [{"section": row["id"], "outcome": _outcome(row)} for row in written]
    assembly = _assembly_of(written)
    date = str(ctx.get("date_label") or ctx.get("as_of") or "")
    alerts = []
    if built.get("pins"):
        detail = ", ".join(
            f"{pin['symbol']} {pin['field']} {pin.get('stated')} vs {pin['pct']}" for pin in built["pins"]
        )
        alerts.append(f"BRIEF SKELETON CHECK FAILED {date}: facts_not_pinned {detail}")
    if assembly != "full":
        alerts.append(_loud_alert(date, written))
    calls = sum(len(row.get("calls") or []) for row in written)
    return {
        "sections": sections,
        "movers": movers_out,
        "headlines": built["headlines"],
        "tape": built["tape"],
        "tape_caption": built["tape_caption"],
        "section_outcomes": outcomes,
        "scenarios": scenarios,
        "brief_sources": {
            "event": "brief_full",
            "tape_caption": built["tape_caption"],
            "modelCalls": calls,
            "assembly": assembly,
        },
        "slack": preview(written, {"sections": len(written), "full": sum(1 for row in written if row.get("source") != "skeleton")}),
        "assembly": assembly,
        "alerts": alerts,
        "pins": built["pins"],
        "specs": specs,
        "written": written,
        "index_sentence": built.get("index_sentence") or "",
        "premarket_sentence": built.get("premarket_sentence") or "",
    }


def assemble_full(
    ctx: Dict[str, Any],
    primary: Optional[Callable[[str], str]],
    backup: Optional[Callable[[str], str]] = None,
    *,
    alert: Optional[Callable[[str], None]] = None,
    at: Optional[datetime] = None,
    sleep=time.sleep,
) -> Dict[str, Any]:
    """Model-write every section. The skeleton is only the per-section fallback."""
    date = str(ctx.get("date_label") or ctx.get("as_of") or "")
    if primary is None:
        note = f"BRIEF MODEL MISSING {date}"
        if alert:
            alert(note)
        raise RuntimeError(note)
    started = time.monotonic()
    built = build_skeleton(ctx)
    specs = section_specs(ctx, built)
    result = run_brief(specs, primary, backup, sleep=sleep, as_of=str(ctx.get("as_of") or ""))
    if _before_815(at) and any(row.get("source") == "skeleton" for row in result["sections"]):
        result = retry_skeletons(result, specs, primary, backup, sleep=sleep)
    mapped = _map_full(ctx, built, specs, result["sections"])
    mapped["brief_sources"]["ms"] = int((time.monotonic() - started) * 1000)
    mapped["elapsed_s"] = round(time.monotonic() - started, 3)
    return mapped


def persist_calls(path: str, result: Dict[str, Any]) -> None:
    import os
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        for section in result["sections"]:
            for call in section["calls"]:
                handle.write(json.dumps({"section": section["id"], "model": call["model"], "raw": call["raw"]}) + "\n")
