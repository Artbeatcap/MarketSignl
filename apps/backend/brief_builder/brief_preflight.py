"""BRIEF PREFLIGHT: the known days, replayed before every real 7:30 build.

Nov 24 and Dec 1 are catalyst_cluster.run_fixtures (exact card reasons, live
news window). Dec 3 and Dec 4 are recorded inputs under fixtures/brief/,
replayed offline through the skeleton, the lead-story pass and the gates,
and compared with exact expected text. A failure holds the send and alerts.

Record a fixture (overwrites inputs, keeps nothing from the model):
    venv/bin/python tasks.py --asOf 2026-12-04 --clock 2026-12-04T21:30:00-05:00 --record-fixture
Check without building:
    venv/bin/python tasks.py --preflight
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("brief_preflight")

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "brief"
OFFLINE_DATES = ("2026-12-03", "2026-12-04", "2026-12-07")


def _article(raw: Dict[str, Any]) -> Any:
    from catalyst_cluster import Article, _parse_time

    return Article(
        title=raw["title"],
        description=raw.get("description") or "",
        url=raw.get("url") or "",
        published=_parse_time(raw["published_utc"]),
        published_utc=raw["published_utc"],
        tickers=list(raw.get("tickers") or []),
        keywords=list(raw.get("keywords") or []),
        publisher=raw.get("publisher") or "",
    )


def _article_dict(article: Any) -> Dict[str, Any]:
    return {
        "title": article.title,
        "description": article.description,
        "url": article.url,
        "published_utc": article.published_utc,
        "tickers": list(article.tickers),
        "keywords": list(article.keywords),
        "publisher": article.publisher,
    }


class Recorder:
    """Wraps the lead-story inputs so a live build can be replayed offline."""

    def __init__(self) -> None:
        self.fetches: Dict[str, List[Dict[str, Any]]] = {}
        self.eligible: Dict[str, bool] = {}
        self.companies: Dict[str, str] = {}

    def fetch(self, inner: Callable) -> Callable:
        def wrapped(ticker, start, end):
            rows, meta = inner(ticker, start, end)
            self.fetches[_fetch_key(ticker, start, end)] = [_article_dict(a) for a in rows]
            return rows, meta
        return wrapped

    def wrap_eligible(self, inner: Callable[[str], bool]) -> Callable[[str], bool]:
        def wrapped(ticker: str) -> bool:
            value = bool(inner(ticker))
            self.eligible[ticker] = value
            return value
        return wrapped

    def wrap_company(self, inner: Callable[[str], str]) -> Callable[[str], str]:
        def wrapped(ticker: str) -> str:
            value = inner(ticker)
            self.companies[ticker] = value
            return value
        return wrapped


def _fetch_key(ticker: Optional[str], start: datetime, end: datetime) -> str:
    return f"{ticker or ''}|{start.strftime('%Y-%m-%dT%H:%M:%SZ')}|{end.strftime('%Y-%m-%dT%H:%M:%SZ')}"


def replay_lead(inputs: Dict[str, Any]) -> Dict[str, Any]:
    import lead_story

    fetches = inputs["fetches"]

    def fetch(ticker, start, end):
        return [_article(raw) for raw in fetches.get(_fetch_key(ticker, start, end), [])], {}

    eligible = inputs["eligible"]
    companies = inputs.get("companies") or {}
    return lead_story.find_lead_story(
        session=inputs["session"],
        window_start_utc=datetime.fromisoformat(inputs["window_start_utc"]),
        cutoff_utc=datetime.fromisoformat(inputs["cutoff_utc"]),
        baseline_start_utc=datetime.fromisoformat(inputs["baseline_start_utc"]),
        weekday=inputs["weekday"],
        moves=inputs["moves"],
        seed_tickers=inputs["seeds"],
        fetch=fetch,
        eligible=lambda t: bool(eligible.get(t, False)),
        company_of=lambda t: companies.get(t, ""),
    )


def render_offline(fixture: Dict[str, Any]) -> Dict[str, Any]:
    """Skeleton plus gates on the recorded context. No model, no network."""
    import brief_gates
    from brief_facts import pin_percent
    from brief_skeleton import build_skeleton

    ctx = dict(fixture["ctx"])
    lead = replay_lead(fixture["lead_inputs"]).get("lead")
    ctx["lead_story"] = lead
    built = build_skeleton(ctx)
    floor = {
        "sections": dict(built["sections"]),
        "movers": [
            {**mover, "why": next((c["text"] for c in built["cards"] if c["ticker"] == str(mover.get("ticker") or "").upper()), mover.get("why"))}
            for mover in ctx.get("movers") or []
        ],
        "headlines": list(built["headlines"]),
        "scenarios": [],
    }
    moves = {}
    for ticker, bars in (ctx.get("bars") or {}).items():
        pinned = pin_percent(None, bars, ctx["as_of"])
        if pinned.get("pct") is not None:
            moves[ticker] = float(pinned["pct"])
    for ticker, pct in ((lead or {}).get("moves") or {}).items():
        moves.setdefault(ticker, float(pct))
    import move_words

    guidance = fixture.get("guidance") or {}

    def guidance_for(ticker: str):
        sources = guidance.get(ticker) or []
        for description in [sources] if isinstance(sources, str) else sources:
            line = move_words.guidance_sentence(description)
            if line:
                return line
        return None

    gates = brief_gates.apply(
        floor,
        moves=moves,
        lead=lead,
        index_sentence=built.get("index_sentence") or "",
        weekday=built.get("weekday") or "",
        companies={str(m.get("ticker") or "").upper(): str(m.get("companyName") or "") for m in ctx.get("movers") or []},
        guidance_for=guidance_for,
        no_catalyst=brief_gates.no_catalyst_tickers(ctx.get("movers") or []),
        premarket_sentence=built.get("premarket_sentence") or "",
    )
    opening = floor["sections"]["opening_bias"]
    return {
        "opening_first_two": " ".join(move_words.split_sentences(opening)[:2]),
        "cards": [f"{m['ticker']}: {m['why']}" for m in floor["movers"]],
        "headline_1": (floor["headlines"] or [{}])[0].get("headline", ""),
        "unrepaired": gates["unrepaired"],
        "lead_sentence": (lead or {}).get("sentence"),
        "data_stale": bool(fixture.get("data_stale")),
        "preheader": floor.get("preheader") or "",
    }


def check_offline(as_of: str) -> List[str]:
    path = FIXTURE_DIR / f"{as_of}.json"
    if not path.exists():
        return [f"{as_of}: fixture missing at {path}"]
    fixture = json.loads(path.read_text(encoding="utf-8"))
    expected = fixture.get("expected")
    if not expected:
        return [f"{as_of}: fixture has no expected text"]
    got = render_offline(fixture)
    failures = []
    for key, want in expected.items():
        if got.get(key) != want:
            failures.append(f"{as_of} {key}: got {got.get(key)!r} expected {want!r}")
    return failures


def run_preflight(as_of: str, post: Optional[Callable[[str], None]] = None) -> List[str]:
    """Posts BRIEF PREFLIGHT <asOf> pass|fail. Returns the failures; any failure holds the send."""
    failures: List[str] = []
    try:
        from catalyst_cluster import run_fixtures

        failures.extend(run_fixtures())
    except Exception as exc:
        failures.append(f"run_fixtures crashed: {exc}")
    for day in OFFLINE_DATES:
        try:
            failures.extend(check_offline(day))
        except Exception as exc:
            failures.append(f"{day}: offline fixture crashed: {exc}")
    line = f"BRIEF PREFLIGHT {as_of} {'fail' if failures else 'pass'}"
    if failures:
        line += "\n" + "\n".join(failures[:12])
    logger.warning("%s", line) if failures else logger.info("%s", line)
    if post:
        post(line)
    return failures


def write_fixture(as_of: str, ctx: Dict[str, Any], lead_inputs: Dict[str, Any], *, data_stale: bool, guidance: Dict[str, List[str]]) -> Path:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    path = FIXTURE_DIR / f"{as_of}.json"
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    keep = {key: ctx.get(key) for key in (
        "date_label", "tape", "sectors", "movers", "levels", "catalyst_bullets", "as_of", "headlines",
        "bars", "quotes", "articles", "weights", "published_before",
    )}
    for mover in keep.get("movers") or []:
        mover.pop("catalyst_qa", None)
    body = {
        "asOf": as_of,
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
        "ctx": keep,
        "lead_inputs": lead_inputs,
        "data_stale": data_stale,
        "guidance": guidance,
        "expected": previous.get("expected"),
    }
    path.write_text(json.dumps(body, indent=1, default=str), encoding="utf-8")
    return path


def freeze_expected(as_of: str) -> Dict[str, Any]:
    """Writes the current offline output as the expected text. Review the diff before committing."""
    path = FIXTURE_DIR / f"{as_of}.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    got = render_offline(fixture)
    fixture["expected"] = {
        key: got[key] for key in ("opening_first_two", "cards", "headline_1", "unrepaired", "data_stale")
    }
    path.write_text(json.dumps(fixture, indent=1, default=str), encoding="utf-8")
    return fixture["expected"]
