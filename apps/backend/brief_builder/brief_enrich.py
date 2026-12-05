"""One short model sentence per slot. A bad sentence is dropped. The skeleton stays."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from typing import Any, Callable, Dict, List, Optional

from brief_facts import COMPANY_NAMES

BANNED = re.compile(
    r"no company news explains|flow-driven|hey guys|have a (great|good) day|here's your morning",
    re.I,
)
CAUSE = re.compile(r"\b(because|driven by|due to|following)\b|\bafter\b|\bon\b", re.I)
PRIOR_WORD = re.compile(r"\b(yesterday|closed|monday|tuesday|wednesday|thursday|friday)\b", re.I)
PRE_WORD = re.compile(
    r"\b(this morning|pre-?market|futures|overnight|(?:at|into|toward) the open|(?:cautious|higher|lower|firm|weak|soft) open|"
    r"open (?:higher|lower))\b",
    re.I,
)
_FILLER = r"(\s+(?:(?:just|only|about|roughly|nearly|almost|around|by|a|mere)\s+){0,2})"
SIGNED_AFTER_WORD = re.compile(
    r"\b(down|fell|falling|dropped|dropping|off|lost|losing|declined|declining|slid|sliding|lower|shed|shedding|"
    r"slipped|slipping|eased|easing|retreated|retreating|sank|sinking|tumbled|tumbling|plunged|plunging|gave up|giving up)"
    + _FILLER + r"[-\u2212](?=\d)"
    r"|\b(up|rose|rising|gained|gaining|added|adding|climbed|climbing|higher|jumped|jumping|rallied|rallying|surged|surging)"
    + _FILLER + r"\+(?=\d)",
    re.I,
)
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.]+)\s*\}\}")
TICKER = re.compile(r"\$([A-Z]{1,5})\b")
ALLCAPS = re.compile(r"\b[A-Z]{1,5}\b")
WORD = re.compile(r"[A-Za-z0-9'$.{}%+-]+")
CLOSED_AT = re.compile(
    r"\b(?:closed|finished|ended|settled)\b(?:\s+[A-Za-z0-9.'{}$%-]+){0,6}\s+at\s+\{\{\s*([^}]+)\s*\}\}",
    re.I,
)
LEVEL_BIND = re.compile(
    r"\b(?:support|resistance|floor|ceiling)\b(?:\s+[A-Za-z0-9.'{}$%-]+){0,6}\s+\{\{\s*([^}]+)\s*\}\}",
    re.I,
)
CLOSED_VALUE = re.compile(
    r"\b(?:closed|finished|ended|settled)\b(?:\s+[A-Za-z0-9.'{}$%-]+){0,6}\s+\{\{\s*([^}]+)\s*\}\}",
    re.I,
)
NOT_TICKERS = {"AM", "PM", "ET", "US", "OK", "AI"}
# "edging down SPY.prior_pct": a fact key the model wrote without braces, which _fill never replaces.
BARE_KEY = re.compile(
    r"(?<![{\w$])(?:[A-Z]{1,6}|lead|sectors|weekday|calendar|contributors|headlines)\.(?:[a-z][a-z_]*[a-z]|[SR]\d)\b"
)
INDEX_CASE = re.compile(r"(?<![$\w])(spy|qqq|iwm|dia)(?!\w)", re.I)

Model = Callable[[str], str]
PER_SLOT_S = 20.0
BUDGET_S = 90.0


def _fill(text: str, values: Dict[str, str]) -> str:
    def repl(match: re.Match) -> str:
        return str(values.get(match.group(1), match.group(0)))

    filled = PLACEHOLDER.sub(repl, text)
    return SIGNED_AFTER_WORD.sub(lambda m: (m.group(1) or m.group(3)) + (m.group(2) or m.group(4)), filled)


def _problems(text: str, slot: Dict[str, Any]) -> List[str]:
    codes: List[str] = []
    allowed = {str(t).upper() for t in slot.get("allowed_tickers") or []}
    names = {str(n).lower() for n in slot.get("allowed_names") or []}
    cites = set(slot.get("cites") or [])
    has_catalyst = bool(slot.get("has_catalyst"))
    if BANNED.search(text):
        codes.append("banned_phrase")
    visible = PLACEHOLDER.sub("", text)
    if re.search(r"\d", visible):
        codes.append("literal_number")
    if BARE_KEY.search(visible):
        codes.append("bare_placeholder")
    if any(match.group(1) != match.group(1).upper() for match in INDEX_CASE.finditer(visible)):
        codes.append("ticker_case")
    for ticker in TICKER.findall(text):
        if ticker not in allowed:
            codes.append("unknown_ticker")
    for token in ALLCAPS.findall(PLACEHOLDER.sub(" ", text)):
        if token in NOT_TICKERS or token in allowed:
            continue
        codes.append("unknown_ticker")
    for company in COMPANY_NAMES:
        if company in names or company.upper() in allowed:
            continue
        if re.search(rf"(?<![A-Za-z]){re.escape(company)}(?![A-Za-z])", text, re.I):
            codes.append("unknown_ticker")
    for match in CLOSED_AT.finditer(text):
        key = match.group(1).strip()
        if not key.endswith(".close"):
            codes.append("wrong_binding")
    for match in LEVEL_BIND.finditer(text):
        key = match.group(1).strip()
        if not re.search(r"\.[SR]\d*$", key):
            codes.append("wrong_binding")
    for match in CLOSED_VALUE.finditer(text):
        key = match.group(1).strip()
        if "pct" in key and not key.endswith(".prior_pct"):
            codes.append("wrong_binding")
        if re.search(r"\.[SR]\d*$", key):
            codes.append("wrong_binding")
    prior_cites = [
        cite for cite in cites
        if ".prior_" in cite or cite.endswith(".prior_pct") or cite.endswith(".prior") or cite == "weekday.prior"
    ]
    pre_cites = [cite for cite in cites if ".pre_" in cite or cite.startswith("pre_")]
    if PRIOR_WORD.search(text) and not prior_cites:
        codes.append("window_mismatch")
    if PRE_WORD.search(text) and not pre_cites:
        codes.append("window_mismatch")
    # "after {{weekday.prior}}" is the session order, not a cause.
    cause_text = re.sub(r"\bafter\s+(\{\{[^}]*prior[^}]*\}\}|the prior)", " ", text, flags=re.I)
    if CAUSE.search(cause_text) and not has_catalyst:
        codes.append("ungrounded_cause")
    if len(WORD.findall(text)) > 35:
        codes.append("long_sentence")
    return list(dict.fromkeys(codes))


def _parse_json(raw: str) -> Optional[dict]:
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


def _ask(model: Model, slot: Dict[str, Any], reason: str = "") -> str:
    payload = {
        "slot": slot.get("id"),
        "facts": slot.get("facts") or {},
        "allowed_tickers": slot.get("allowed_tickers") or [],
        "instruction": (
            "Return one JSON object and nothing else: {\"text\": \"...\", \"cites\": [\"<fact key>\"]}. "
            "One or two sentences. Cite only keys in facts. "
            "Do not write a digit, including a quarter or a year. Use placeholders such as {{SPY.prior_pct}}. "
            "Do not name a ticker, company, or person that is not in allowed_tickers or the facts. "
            "Do not use because, on, after, driven by, due to, or following unless the facts include a catalyst."
        ),
    }
    if reason:
        payload["retry_reason"] = reason
    raw = model(json.dumps(payload))
    parsed = _parse_json(raw)
    if not isinstance(parsed, dict):
        return ""
    text = str(parsed.get("text") or "").strip()
    cites = parsed.get("cites") if isinstance(parsed.get("cites"), list) else []
    slot["cites"] = [str(cite) for cite in cites]
    return text


def enrich_slot(slot: Dict[str, Any], model: Model) -> Dict[str, Any]:
    try:
        text = _ask(model, slot)
    except Exception:
        return {"id": slot.get("id"), "text": "", "codes": ["timeout"], "kept": False}
    codes = _problems(text, slot) if text else ["empty"]
    if codes and text:
        text = _ask(model, slot, ", ".join(codes))
        codes = _problems(text, slot) if text else ["empty"]
    if not text or codes:
        return {"id": slot.get("id"), "text": "", "codes": codes or ["empty"], "kept": False}
    filled = _fill(text, slot.get("values") or {})
    return {"id": slot.get("id"), "text": filled, "codes": [], "kept": True}


def enrich_slots(slots: List[Dict[str, Any]], model: Optional[Model], *, budget_s: float = BUDGET_S) -> List[Dict[str, Any]]:
    if model is None:
        return [{"id": slot.get("id"), "text": "", "codes": ["no_model"], "kept": False} for slot in slots]
    import time

    started = time.monotonic()
    results: List[Optional[Dict[str, Any]]] = [None] * len(slots)

    def run(index: int, slot: Dict[str, Any]) -> None:
        results[index] = enrich_slot(slot, model)

    pool = ThreadPoolExecutor(max_workers=max(1, len(slots)))
    futures = []
    try:
        for index, slot in enumerate(slots):
            if time.monotonic() - started >= budget_s:
                results[index] = {"id": slot.get("id"), "text": "", "codes": ["timeout"], "kept": False}
                continue
            futures.append((index, pool.submit(run, index, slot)))
        for index, future in futures:
            remaining = max(0.01, budget_s - (time.monotonic() - started))
            try:
                future.result(timeout=min(PER_SLOT_S, remaining))
            except FuturesTimeout:
                results[index] = {"id": slots[index].get("id"), "text": "", "codes": ["timeout"], "kept": False}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return [item or {"id": slots[i].get("id"), "text": "", "codes": ["timeout"], "kept": False} for i, item in enumerate(results)]
