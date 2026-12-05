#!/usr/bin/env python3
"""
daily_brief_v2.py — Drop-in replacement for the legacy daily/morning brief builder.

Same contract as weekly_brief_v2:
  code owns the numbers + the LLM owns the synthesis
  (structured DATA FEED -> fixed sections -> voice pass -> anti-fabrication gates)
"""

from __future__ import annotations

import os
import re
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from market_brief_generator import (
    NY,
    BriefDataUnavailable,
    BRIEF_MODEL,
    fetch_stock_prices_strict,
    has_valid_price_data,
    calculate_expected_range,
    filter_market_headlines,
    fetch_economic_calendar_today,
    fetch_economic_calendar_range,
    _compute_daily_weekly_levels,
    _rewrite_in_voice,
)

logger = logging.getLogger("daily_brief_v2")

JUNK_MIN_PRICE = float(os.getenv("JUNK_MIN_PRICE", "5"))
JUNK_MAX_PRICE = float(os.getenv("JUNK_MAX_PRICE", "2000"))
JUNK_MIN_ABS_PCT = float(os.getenv("JUNK_MIN_ABS_PCT", "1.5"))
JUNK_MAX_ABS_PCT = float(os.getenv("JUNK_MAX_ABS_PCT", "35"))

SECTOR_ETFS: List[Tuple[str, str]] = [
    ("XLK", "Technology"), ("XLF", "Financials"), ("XLV", "Health Care"),
    ("XLY", "Consumer Discretionary"), ("XLP", "Consumer Staples"),
    ("XLE", "Energy"), ("XLI", "Industrials"), ("XLB", "Materials"),
    ("XLRE", "Real Estate"), ("XLU", "Utilities"), ("XLC", "Communication Svcs"),
]

_HEADLINE_SEEN_PATH = Path(__file__).resolve().parent / "data" / "headline_ids_last.json"
_HEADLINE_HISTORY_DAYS = 4
_HR_RE = re.compile(r"^\s*-{3,}\s*$", re.MULTILINE)
_GREETING_RE = re.compile(
    r"^\s*((hey|hi|hello)(\s+(guys|everyone|team))?[,.!]*)\s*"
    r"(here is your morning brief[.!]*)?\s*",
    re.IGNORECASE,
)
_SIGNOFF_RE = re.compile(
    r"\s*(have a (great|good) (day|one)(\s+guys)?[.!]*)\s*$",
    re.IGNORECASE,
)


def _session_date_for_brief(now: datetime) -> str:
    if now.weekday() == 0:  # Monday → Friday
        return (now - timedelta(days=3)).strftime("%Y-%m-%d")
    return (now - timedelta(days=1)).strftime("%Y-%m-%d")


def _sanitize_ai_field(text: str) -> str:
    cleaned = _HR_RE.sub("", text or "")
    cleaned = _GREETING_RE.sub("", cleaned)
    cleaned = _SIGNOFF_RE.sub("", cleaned)
    return cleaned.strip()


_BASE_ALLOWED = {"SPY", "QQQ", "IWM", "VIX", "DIA", "TLT", "HYG", "GLD", "USO"}
_BASE_ALLOWED |= {etf for etf, _ in SECTOR_ETFS}

DAILY_EMAIL_SYSTEM = """You are the lead market strategist for a sharp, credible fintwit desk
(think Bilello/Unusual Whales register: plain, declarative, no hype, numbers attached to claims).
You write the DAILY / morning brief email for US options/swing traders before or into the cash open.

NON-NEGOTIABLE RULES
- Use ONLY the DATA FEED — index drivers, tape, internals, sectors, movers,
  levels, catalysts, and headlines. Never invent tickers, levels, percentages,
  dates, or catalysts beyond what appears there.
- If INDEX DRIVERS is non-empty, the opening bias MUST name the first driver
  listed and state, in plain language, what happened at that company to move
  it. The reason is the point — do not simply say a stock is up.
- Describe a driver's effect on the index in words, never as a figure. Do not
  use basis points, index contribution percentages, or any weighting
  arithmetic. "Effectively the whole of yesterday's gain" is correct;
  "contributed 47 bps" is not.
- If MARKET BREADTH is present, characterise participation in one clause, in
  plain language, never as a statistic:
    narrow → the move was carried by a small number of large names; most of
             the market did not participate
    broad  → participation was wide; the move did not depend on any one name
    offset → a few heavyweights moved against the broader tape
    mixed  → say nothing about breadth at all
- Every ticker you name with a $ MUST appear in the feed. If it's not in the feed, don't name it.
- No financial advice. Analysis, context, and level-based scenarios only — never "buy/sell".
- US Eastern Time, US market focus. Round sensibly.
- If a data point is missing, write around it; do not guess or fill it.
- Greetings and sign-offs belong ONLY in the GREETING and SIGN-OFF sections.
  Every other section contains only its own analysis — no conversational
  framing ("hey guys", "have a great day") and no markdown rules (---).

VOICE
- Short sentences. Active voice. Confident, not breathless.
- "The market isn't crashing, it's rotating — know the difference." That register.
- Lead with what matters for today's session, then the level that decides the day.

OUTPUT FORMAT — emit EXACTLY these H2 sections, in this order, nothing before or after:

## GREETING
One short line addressing the reader (e.g. "Hey guys, here's your morning brief."). No market content.

## OPENING BIAS
One tight paragraph (2-3 sentences): the single biggest overnight / premarket driver and the bias it sets for the cash session.

## SESSION SETUP
2-4 short paragraphs of connective narrative tying the overnight tape, sector tone, breadth (if present), and the notable gaps/movers together.
Reference real SPY/QQQ % from the feed. This is the heart of the email.

## KEY LEVEL
One sentence (or two): the single most important level to watch today and what a break/hold means.
Use a level from the feed (pivots or index spot). Name the instrument.

## TODAY'S WATCH
1-2 short paragraphs: how the session could unfold given today's catalysts and the technical setup.
Do NOT dump the calendar — that's rendered separately. Synthesize the implication.

## BIGGEST RISK
One paragraph (2-3 sentences): the cleanest bear/bull risk into today's close, grounded in feed data
(gaps, vol, rates, positioning, the driver).

## SIGN-OFF
One short closing line (e.g. "Have a great day guys!"). No market content.
"""


def _fmt_date_label(now: datetime) -> str:
    return f"{now.strftime('%A, %B')} {now.day}, {now.year}"


def _parse_num(s: Any) -> Optional[float]:
    try:
        return float(str(s).replace("%", "").replace(",", "").replace("$", "").strip())
    except Exception:
        return None


def _parse_move_pct(move: Any) -> Optional[float]:
    if move is None:
        return None
    if isinstance(move, (int, float)):
        return float(move)
    return _parse_num(move)


def _normalize_gappers(raw: Any) -> List[Dict[str, Any]]:
    """Flatten AH/premarket gappers into weekly-style movers list."""
    items: List[Dict[str, Any]] = []
    buckets: List[Tuple[str, List[Any]]] = []
    if isinstance(raw, dict):
        buckets = [
            ("AH", raw.get("after_hours") or []),
            ("PM", raw.get("premarket") or []),
        ]
    elif isinstance(raw, list):
        buckets = [("", raw)]

    for session_tag, bucket in buckets:
        for m in bucket:
            ticker = (m.get("ticker") or m.get("symbol") or "").upper().strip()
            if not ticker:
                continue
            pct = _parse_move_pct(m.get("move") or m.get("pct") or m.get("gap_pct") or m.get("change_percent"))
            if pct is None:
                continue
            if abs(pct) < JUNK_MIN_ABS_PCT or abs(pct) > JUNK_MAX_ABS_PCT:
                continue
            price = _parse_num(m.get("last") or m.get("current_price") or m.get("price"))
            if price is not None and (price < JUNK_MIN_PRICE or price > JUNK_MAX_PRICE):
                continue
            why = (m.get("why") or m.get("headline") or "").strip()
            if session_tag and why and not why.startswith(session_tag):
                why = f"{session_tag}: {why}"
            elif session_tag and not why:
                why = session_tag
            items.append({
                "ticker": ticker,
                "pct": f"{pct:+.2f}%",
                "dir": "down" if pct < 0 else "up",
                "why": why,
            })

    items.sort(key=lambda x: abs(_parse_num(x["pct"]) or 0), reverse=True)
    # de-dupe by ticker keeping largest abs move
    seen = set()
    out: List[Dict[str, Any]] = []
    for it in items:
        if it["ticker"] in seen:
            continue
        seen.add(it["ticker"])
        out.append(it)
    return out[:8]


def _movers_from_av() -> List[Dict[str, Any]]:
    raw = fetch_top_movers_av() or []
    cleaned: List[Dict[str, Any]] = []
    for m in raw:
        ticker = (m.get("ticker") or "").upper().strip()
        price = _parse_num(m.get("price"))
        pct = _parse_num(m.get("change_percent"))
        if not ticker or pct is None:
            continue
        if price is not None and (price < JUNK_MIN_PRICE or price > JUNK_MAX_PRICE):
            continue
        if abs(pct) < JUNK_MIN_ABS_PCT or abs(pct) > JUNK_MAX_ABS_PCT:
            continue
        cleaned.append({
            "ticker": ticker,
            "pct": f"{pct:+.2f}%",
            "dir": "down" if pct < 0 else "up",
            "why": (m.get("why") or m.get("headline") or "").strip(),
        })
    cleaned.sort(key=lambda x: abs(_parse_num(x["pct"]) or 0), reverse=True)
    return cleaned[:6]


def _movers_from_internals(movers_raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    for bucket in ("gainers", "losers"):
        for m in movers_raw.get(bucket) or []:
            sym = (m.get("symbol") or "").upper().strip()
            pct_val = m.get("pct")
            if not sym or pct_val is None:
                continue
            try:
                pct_f = float(pct_val)
            except (TypeError, ValueError):
                continue
            if abs(pct_f) > JUNK_MAX_ABS_PCT or abs(pct_f) < JUNK_MIN_ABS_PCT:
                continue
            cleaned.append({
                "ticker": sym,
                "pct": f"{pct_f:+.2f}%",
                "dir": "down" if pct_f < 0 else "up",
                "why": "",
            })
    cleaned.sort(key=lambda x: abs(_parse_num(x["pct"]) or 0), reverse=True)
    return cleaned[:6]


def _fetch_session_internals(session: str) -> Optional[Dict[str, Any]]:
    if not (os.getenv("MASSIVE_API_KEY") or os.getenv("POLYGON_API_KEY")):
        return None
    try:
        from market_internals import get_market_internals

        return get_market_internals(session_date=session)
    except Exception as e:
        logger.warning("market_internals failed: %s", e)
        return None


def _headline_id(item: Dict[str, Any]) -> str:
    return str(item.get("id") or item.get("url") or item.get("headline") or "").strip().lower()


def _headline_dt(item: Dict[str, Any]) -> Optional[datetime]:
    ts = item.get("datetime")
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=NY)
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(float(ts), tz=NY)
    published = item.get("published_utc") or item.get("published")
    if isinstance(published, str):
        try:
            dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
            return dt.astimezone(NY)
        except ValueError:
            return None
    return None


def _real_market_news() -> List[Dict[str, Any]]:
    """
    Source headlines only from the live news API. market_brief_generator's
    fetch_news() falls back to GPT-invented and hardcoded sample headlines
    when the feed is empty — a newsletter must never print those.
    """
    from massive_client import get_market_news

    # Fetch deep: the market-keyword filter keeps roughly a fifth, and multi-day
    # dedupe eats into that again, so a 20-item pull can leave the section empty.
    return get_market_news(limit=100) or []


def _window_news(cutoff: datetime, start: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """The market feed as it stood at the cutoff, for a replay. The live feed is only ever the latest."""
    from catalyst_cluster import fetch_window

    start = start or cutoff - timedelta(hours=24)
    rows, _meta = fetch_window(None, start.astimezone(timezone.utc), cutoff.astimezone(timezone.utc))
    return [
        {
            "headline": article.title,
            "summary": article.description,
            "published_utc": article.published_utc,
            "url": article.url,
            "tickers": article.tickers,
        }
        for article in rows
    ]


def _session_close_utc(session: str) -> datetime:
    day = datetime.strptime(session, "%Y-%m-%d")
    return day.replace(hour=16, tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)


def _headlines_feed(
    limit: int = 8, *, live: bool = True, cutoff: Optional[datetime] = None, oldest: Optional[datetime] = None
) -> List[Dict[str, str]]:
    """Articles from the earlier of 24h before the cutoff and `oldest` (the prior session), up to the cutoff."""
    import brief_clock

    cutoff = cutoff or brief_clock.news_cutoff()
    day_back = cutoff - timedelta(hours=24)
    oldest = min(day_back, oldest) if oldest is not None else day_back
    try:
        raw = filter_market_headlines(_real_market_news() if live else _window_news(cutoff, oldest)) or []
    except Exception as e:
        logger.warning("headline fetch failed: %s", e)
        return []

    fresh: List[Dict[str, Any]] = []
    for h in raw:
        title = (h.get("headline") or "").strip()
        if not title:
            continue
        dt = _headline_dt(h)
        if dt is not None and (dt < oldest or dt > cutoff):
            continue
        fresh.append(h)

    # Only suppress headlines used on PREVIOUS days. Keying by day makes the
    # build idempotent: a preview, a retry, or a second run in the same
    # session picks the same articles instead of consuming them and leaving
    # the real send with nothing. A replay neither reads nor writes the history.
    today = brief_clock.as_of()
    history: Dict[str, List[str]] = {}
    if live:
        try:
            if _HEADLINE_SEEN_PATH.exists():
                loaded = json.loads(_HEADLINE_SEEN_PATH.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    history = {str(k): list(v) for k, v in loaded.items()}
        except Exception:
            history = {}

    seen = {hid for day, ids in history.items() if day != today for hid in ids}
    deduped = [h for h in fresh if _headline_id(h) not in seen]
    chosen = deduped[:limit]

    if live:
        try:
            _HEADLINE_SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
            history[today] = [hid for h in chosen if (hid := _headline_id(h))]
            keep_from = (cutoff - timedelta(days=_HEADLINE_HISTORY_DAYS)).date().isoformat()
            history = {day: ids for day, ids in history.items() if day >= keep_from}
            _HEADLINE_SEEN_PATH.write_text(json.dumps(history), encoding="utf-8")
        except Exception as exc:
            logger.warning("headline id cache write failed: %s", exc)

    out: List[Dict[str, str]] = []
    for h in chosen:
        title = (h.get("headline") or "").strip()
        summary = (h.get("summary_2to5") or h.get("summary") or "").strip()
        row = {"headline": title[:180], "summary": summary[:240]}
        published = h.get("published_utc") or h.get("published") or ""
        if published:
            row["published_utc"] = str(published)
        if h.get("url"):
            row["url"] = str(h["url"])
        out.append(row)
    return out


def _today_catalysts(now: datetime, live: bool = True) -> List[Dict[str, str]]:
    cats = []
    if live:
        try:
            cats = fetch_economic_calendar_today() or []
        except Exception:
            cats = []
    if not cats:
        try:
            cats = fetch_economic_calendar_range(days_ahead=1, start=now) or []
        except Exception:
            cats = []
    out: List[Dict[str, str]] = []
    for c in cats[:8]:
        out.append({
            "date": (c.get("time") or c.get("date") or "Today").strip() or "Today",
            "event": (c.get("event") or "").strip(),
            "why": (c.get("why") or c.get("impact") or "").strip(),
        })
    return [b for b in out if b["event"]]


def _tape_reference(tape, symbol: str):
    for cell in tape or []:
        if str(cell.get("symbol") or "").upper() != symbol:
            continue
        raw = str(cell.get("price") or "").replace("$", "").replace(",", "")
        try:
            value = float(raw)
        except ValueError:
            return None
        return value if value > 0 else None
    return None


def pivot_candidates(piv: Dict[str, Any]) -> Dict[str, float]:
    """Daily S1/S2/R1/R2, their S3/R3 extensions, and the weekly pivots, keyed by name."""
    raw: Dict[str, float] = {}
    for prefix, key in (("", "daily"), ("W", "weekly")):
        supports = list(piv.get(f"{key}_supports") or [])
        resistances = list(piv.get(f"{key}_resistances") or [])
        for index, value in enumerate(supports[:2]):
            raw[f"{prefix}S{index + 1}"] = float(value)
        for index, value in enumerate(resistances[:2]):
            raw[f"{prefix}R{index + 1}"] = float(value)
    if all(name in raw for name in ("S1", "S2", "R1", "R2")):
        pivot = (raw["R2"] + raw["S2"]) / 2.0
        high = 2 * pivot - raw["S1"]
        low = 2 * pivot - raw["R1"]
        raw["S3"] = low - 2 * (high - pivot)
        raw["R3"] = high + 2 * (pivot - low)
    return raw


def place_levels(raw: Dict[str, float], reference: Optional[float]) -> Dict[str, Optional[float]]:
    """Nearest pivot below the reference is support, nearest above is resistance.

    A gap past every daily pivot (Dec 3: SPY 729.78 premarket under S2 734.41)
    reaches for S3/R3 and the weekly pivots before giving up on a side.
    """
    from brief_facts import classify_levels

    if not reference:
        return {
            "support": raw.get("S1"), "support2": raw.get("S2"),
            "resistance": raw.get("R1"), "resistance2": raw.get("R2"), "level_side_wrong": [],
        }
    daily = {k: v for k, v in raw.items() if k in ("S1", "S2", "R1", "R2")}
    placed = classify_levels(raw, reference)
    placed["level_side_wrong"] = classify_levels(daily, reference)["level_side_wrong"] if daily else []
    return placed


def _levels_from_pivots(now=None, references=None, errors: Optional[List[str]] = None) -> Dict[str, Any]:
    """Pivots from the last completed session, then labelled against the tape price.

    `errors` collects symbols whose pivot data could not be fetched; a symbol
    omitted because the price gapped past its pivots is not an error.
    """
    references = references or {}
    levels: Dict[str, Any] = {}
    for sym in ("SPY", "QQQ"):
        try:
            piv = _compute_daily_weekly_levels(sym, now)
        except Exception as e:
            logger.warning("daily pivots failed for %s: %s", sym, e)
            if errors is not None:
                errors.append(sym)
            continue
        raw = pivot_candidates(piv)
        if not raw:
            continue
        ref = references.get(sym)
        placed = place_levels(raw, ref)
        if placed.get("level_side_wrong"):
            logger.warning(
                "level_side_wrong %s %s vs reference %.2f — reclassified",
                sym, placed["level_side_wrong"], ref,
            )
        support, support2 = placed["support"], placed["support2"]
        resistance, resistance2 = placed["resistance"], placed["resistance2"]
        if support is None or resistance is None:
            logger.warning("levels for %s omitted: no pivot beyond the reference on one side", sym)
            continue
        levels[sym.lower()] = {
            "pivot": None,
            "support": f"{support:.2f}",
            "support2": f"{support2:.2f}" if support2 is not None else None,
            "resistance": f"{resistance:.2f}",
            "resistance2": f"{resistance2:.2f}" if resistance2 is not None else None,
        }
    return levels


def _levels_from_expected_range(prices: Dict[str, Any]) -> Dict[str, Any]:
    er = calculate_expected_range(prices) or {}
    levels: Dict[str, Any] = {}
    for sym in ("spy", "qqq"):
        d = er.get(sym) or {}
        if not d:
            continue
        levels[sym] = {
            "pivot": None,
            "support": f"{d.get('support')}",
            "support2": f"{d.get('support2')}",
            "resistance": f"{d.get('resistance')}",
            "resistance2": f"{d.get('resistance2')}",
        }
    return levels


def _sectors_from_internals(internals: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not internals:
        return []
    out: List[Dict[str, Any]] = []
    for s in internals.get("sectors") or []:
        name = s.get("name")
        etf = s.get("etf")
        pct = s.get("pct")
        if name is None or etf is None or pct is None:
            continue
        try:
            out.append({"name": name, "etf": etf, "pct": round(float(pct), 2)})
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda x: x["pct"], reverse=True)
    return out


def _internals_feed_lines(internals: Optional[Dict[str, Any]]) -> List[str]:
    if not internals:
        return ["  (no prior-session internals)"]
    lines: List[str] = []
    breadth = internals.get("breadth") or {}
    if breadth.get("advancers") is not None and breadth.get("decliners") is not None:
        bl = f"  A/D: {breadth['advancers']} advancers / {breadth['decliners']} decliners"
        if breadth.get("ad_ratio") is not None:
            bl += f" (ratio {breadth['ad_ratio']})"
        lines.append(bl)
    trend = internals.get("trend") or {}
    if trend.get("pct_above") is not None:
        direction = "above" if trend.get("above_50dma") else "below"
        lines.append(f"  SPY {direction} 50DMA by {abs(trend['pct_above']):.2f}%")
    return lines or ["  (no prior-session internals)"]


def _build_feed(
    date_label: str,
    tape: List[Dict[str, Any]],
    sectors: List[Dict[str, Any]],
    movers: List[Dict[str, Any]],
    levels: Dict[str, Any],
    catalysts: List[Dict[str, str]],
    headlines: List[Dict[str, str]],
    internals: Optional[Dict[str, Any]] = None,
    breadth_regime: str = "unknown",
) -> str:
    def fmt_tape(t: Dict[str, Any]) -> str:
        p = f"{t['pct']:+.2f}%" if t.get("pct") is not None else "n/a"
        return f"  {t['symbol']}: {t['price']} ({p})"

    sec_lines = [f"  {s['name']} ({s['etf']}): {s['pct']:+.2f}%" for s in sectors] or ["  (no sector data)"]
    mov_lines = [
        f"  ${m['ticker']}: {m['pct']}"
        + (f" [{m['windowLabel']}]" if m.get("windowLabel") else "")
        + (f" — {m['why']}" if m.get("why") else "")
        for m in movers
    ] or ["  (no qualifying movers/gaps)"]

    # Broken out of the movers list on purpose. A driver is not "a stock that
    # moved" — it is the reason the index is where it is, and burying it among
    # percentage movers is what let an 8.7% NVDA session go unmentioned.
    #
    # Carries the catalyst text and the percentage, never the basis points.
    # Suppressing the figure from the template while feeding it to the model
    # just moves it into the prose two inches above.
    from breadth import drivers_prompt_block

    driver_block = drivers_prompt_block(
        [m for m in movers if m.get("window") == "index_driver"],
        breadth_regime,
    )
    lvl_lines = []
    for sym, d in levels.items():
        lvl_lines.append(
            f"  {sym.upper()}: "
            f"S {d.get('support', 'n/a')}/{d.get('support2', 'n/a')}, "
            f"R {d.get('resistance', 'n/a')}/{d.get('resistance2', 'n/a')}"
        )
    cat_lines = [
        f"  {b['date']} {b['event']}" + (f" — {b['why']}" if b.get("why") else "")
        for b in catalysts
    ] or ["  (no catalysts on calendar)"]
    hl_lines = [
        f"  • {h['headline']}" + (f" — {h['summary']}" if h.get("summary") else "")
        for h in headlines
    ] or ["  (no headlines)"]

    return (
        f"SESSION: {date_label}\n\n"
        f"INDEX TAPE (spot & session/overnight %):\n"
        + "\n".join(fmt_tape(t) for t in tape)
        + "\n\n"
        f"PRIOR SESSION INTERNALS (breadth / trend):\n"
        + "\n".join(_internals_feed_lines(internals))
        + "\n\n"
        f"SECTOR TONE (prior session % when available):\n"
        + "\n".join(sec_lines)
        + "\n\n"
        + driver_block
        + "\n\n"
        f"GAPS / NOTABLE MOVERS (quality-filtered):\n"
        + "\n".join(mov_lines)
        + "\n\n"
        f"KEY LEVELS (daily pivots / expected range):\n"
        + "\n".join(lvl_lines or ["  (no levels)"])
        + "\n\n"
        f"TODAY'S CATALYSTS:\n"
        + "\n".join(cat_lines)
        + "\n\n"
        f"HEADLINES:\n"
        + "\n".join(hl_lines)
        + "\n"
    )


def _allowed_tickers(
    tape: List[Dict[str, Any]],
    sectors: List[Dict[str, Any]],
    movers: List[Dict[str, Any]],
) -> set:
    allowed = set(_BASE_ALLOWED)
    allowed |= {t["symbol"].upper() for t in tape}
    allowed |= {s["etf"].upper() for s in sectors}
    allowed |= {m["ticker"].upper() for m in movers}
    return allowed


def _find_fabricated(text: str, allowed: set) -> List[str]:
    cashtags = set(re.findall(r"\$([A-Z]{1,6})\b", text or ""))
    return sorted(t for t in cashtags if t not in allowed)


def _llm(user: str, max_tokens: int = 1800, temp: float = 0.7) -> str:
    from llm_client import call_claude, text_block

    return call_claude(
        [text_block(DAILY_EMAIL_SYSTEM, cache=True)],
        user,
        model=BRIEF_MODEL,
        max_tokens=max_tokens,
        temperature=temp,
        log_info=True,
    )


def _synthesize(feed: str, allowed: set) -> str:
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise BriefDataUnavailable("ANTHROPIC_API_KEY missing; cannot synthesize daily brief")

    user = f"DATA FEED\n--------\n{feed}\n\nWrite the daily morning email now using ONLY the feed."
    md = _llm(user)

    bad = _find_fabricated(md, allowed)
    if bad:
        logger.warning("daily: fabricated tickers %s — retrying with feedback", bad)
        retry_user = (
            user
            + f"\n\nVIOLATION: you named tickers not in the feed: {', '.join('$' + b for b in bad)}. "
            "Rewrite using ONLY tickers present in the DATA FEED."
        )
        md = _llm(retry_user)
        bad = _find_fabricated(md, allowed)
        if bad:
            logger.error("daily: still fabricating %s — scrubbing offending cashtags", bad)
            for b in bad:
                md = re.sub(rf"\${re.escape(b)}\b", "", md)

    try:
        md = _rewrite_in_voice(md)
    except Exception as e:
        logger.warning("voice pass skipped: %s", e)
    return md


_SECTION_KEYS = {
    "GREETING": "greeting",
    "OPENING BIAS": "opening_bias",
    "SESSION SETUP": "session_setup",
    "KEY LEVEL": "key_level_note",
    "TODAY'S WATCH": "todays_watch",
    "TODAYS WATCH": "todays_watch",
    "BIGGEST RISK": "biggest_risk",
    "SIGN-OFF": "signoff",
    "SIGNOFF": "signoff",
}

# Greeting/sign-off are their own fields; stripping them there would delete
# the voice the model was told to write.
_VERBATIM_SECTION_KEYS = frozenset({"greeting", "signoff"})


def _split_sections(md: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    parts = re.split(r"^##\s+(.+?)\s*$", md, flags=re.MULTILINE)
    for i in range(1, len(parts) - 1, 2):
        header = parts[i].strip().upper()
        body = parts[i + 1].strip()
        key = _SECTION_KEYS.get(header)
        if key:
            out[key] = body
    return out


def _md_paragraphs_to_html(text: str) -> str:
    if not text:
        return ""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    html_blocks = []
    for b in blocks:
        b = _sanitize_ai_field(b)
        if not b:
            continue
        b = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", b)
        b = b.replace("\n", "<br>")
        html_blocks.append(f"<p>{b}</p>")
    return "\n".join(html_blocks)


def build_daily_brief() -> Dict[str, Any]:
    """Assemble the full context for daily_brief.html.jinja (v2)."""
    import time

    import brief_clock

    started = time.monotonic()
    brief_clock.configure_from_env()
    now = brief_clock.now()
    as_of = brief_clock.as_of()
    live = brief_clock.is_live()
    session = brief_clock.prior_session()
    as_of_day = datetime.strptime(as_of, "%Y-%m-%d").replace(tzinfo=NY)
    date_label = _fmt_date_label(as_of_day)
    logger.info(json.dumps({"event": "brief_clock", "asOf": as_of, "clock": now.isoformat(), "live": live, "session": session}))

    def _post(note: str) -> None:
        logger.warning("%s", note)
        try:
            from brief_build_alert import _slack
            _slack(note)
        except Exception as exc:
            logger.warning("brief alert not posted: %s", exc)

    preflight_failures: List[str] = []
    if not brief_clock.is_test():
        from brief_preflight import run_preflight

        preflight_failures = run_preflight(as_of, post=_post)

    bar_maps: Tuple[Dict[str, Any], Dict[str, Any]] = ({}, {})
    try:
        from market_internals import get_session_bar_maps

        today_map, yest_map, _day = get_session_bar_maps(session)
        bar_maps = (today_map or {}, yest_map or {})
    except Exception as exc:
        logger.warning("session bars unavailable for %s: %s", session, exc)

    if live:
        prices = fetch_stock_prices_strict()
    else:
        prices = _prices_from_bars(*bar_maps)
    if not prices or not has_valid_price_data(prices):
        raise BriefDataUnavailable("Missing price data for daily brief")

    data_stale = False
    stale_reasons: List[str] = []

    def _spot(sym: str) -> str:
        v = prices.get(sym, {}).get("current_price")
        return f"${v:,.2f}" if isinstance(v, (int, float)) and v else "—"

    def _chg(sym: str) -> Optional[float]:
        v = prices.get(sym, {}).get("change_percent")
        try:
            return round(float(v), 2) if v is not None else None
        except (TypeError, ValueError):
            return None

    tape: List[Dict[str, Any]] = []
    for sym, label in (("spy", "SPY"), ("qqq", "QQQ"), ("iwm", "IWM"), ("vix", "VIX")):
        pct = _chg(sym)
        if pct is None:
            # A missing VIX quote is one cell. It must not block the send.
            if sym == "vix":
                logger.warning("tape VIX has no percent — left out; brief still sends")
            else:
                data_stale = True
                stale_reasons.append(f"tape_{label}_missing")
                logger.warning("tape %s has no percent — left out of the artifact", label)
            continue
        price = _spot(sym) if sym != "vix" else (
            f"{prices.get('vix', {}).get('current_price'):.2f}"
            if isinstance(prices.get("vix", {}).get("current_price"), (int, float))
            and prices.get("vix", {}).get("current_price")
            else "—"
        )
        tape.append({"symbol": label, "price": price, "pct": pct})

    internals = _fetch_session_internals(session)
    sectors = _sectors_from_internals(internals)
    if not sectors:
        data_stale = True
        stale_reasons.append("sectors_missing")

    movers: List[Dict[str, Any]] = []
    movers_context: Dict[str, Any] = {}
    try:
        from movers_filter import build_notable_movers

        movers = build_notable_movers(
            session, context_out=movers_context, now=brief_clock.news_cutoff(), live=live,
            bar_maps=bar_maps if bar_maps[0] else None,
        )
    except Exception as e:
        logger.warning("notable movers filter failed: %s", e)
        movers = []

    # Pivots belong to the session before asOf, whatever the clock says.
    pivot_errors: List[str] = []
    levels = _levels_from_pivots(
        brief_clock.as_of_morning(), {sym: _tape_reference(tape, sym) for sym in ("SPY", "QQQ")}, pivot_errors
    )
    if not levels:
        levels = _levels_from_expected_range(prices)
        # Stale only when the pivot data itself failed; a gap past every pivot omits the card.
        if len(pivot_errors) == 2:
            data_stale = True
            stale_reasons.append("pivots_failed")

    catalysts = _today_catalysts(brief_clock.as_of_morning(), live=live)
    headlines = _headlines_feed(live=live, oldest=_session_close_utc(session) - timedelta(hours=8))
    if not headlines:
        data_stale = True
        stale_reasons.append("headlines_empty")
    if stale_reasons:
        logger.warning("BRIEF DATA STALE %s: %s", session, ", ".join(stale_reasons))
    # The movers' own sourced catalyst articles come before the general feed.
    mover_heads = [
        {"headline": str(m["catalystTitle"]), "summary": "", "url": str(m["reasonUrl"])}
        for m in movers
        if m.get("catalystTitle") and m.get("reasonUrl") and not m.get("catalyst_is_label") and not m.get("no_catalyst")
    ]
    feed_titles = {h.get("headline") for h in mover_heads}
    headlines = mover_heads + [h for h in headlines if h.get("headline") not in feed_titles]

    recorder = None
    if os.getenv("BRIEF_RECORD_FIXTURE", "").strip() == "1":
        from brief_preflight import Recorder

        recorder = Recorder()
    lead_result = _lead_story(
        session, movers, bar_maps, weekday=datetime.strptime(session, "%Y-%m-%d").strftime("%A"), recorder=recorder
    )
    lead = lead_result.get("lead")
    logger.info(json.dumps({"event": "lead_story", "asOf": as_of, "lead": (lead or {}).get("sentence"), "clusters": lead_result.get("clusters")}, default=str))

    feed = _build_feed(
        date_label, tape, sectors, movers, levels, catalysts, headlines, internals,
        breadth_regime=movers_context.get("breadth_regime", "unknown"),
    )
    allowed = _allowed_tickers(tape, sectors, movers)
    # Headlines may mention names — allow any cashtag already in movers/tape only (strict).
    from brief_full import assemble_full
    from brief_pack import build_fact_pack

    pack = build_fact_pack(as_of, movers, session=session, bar_maps=bar_maps if bar_maps[0] else None, live=live)

    if not os.getenv("ANTHROPIC_API_KEY"):
        note = f"BRIEF MODEL MISSING {date_label}"
        _post(note)
        raise RuntimeError(note)
    try:
        from llm_client import call_claude_observed, text_block
    except Exception as exc:
        note = f"BRIEF MODEL MISSING {date_label}"
        _post(note)
        raise RuntimeError(note) from exc

    def _slot_model(prompt: str) -> str:
        system = (
            "Return one JSON object and nothing else. "
            "No preface. Cite only keys present in the facts. "
            "Do not write a digit. Do not name a ticker that is not allowed."
        )
        observed = call_claude_observed(
            [text_block(system)],
            prompt,
            model=BRIEF_MODEL,
            max_tokens=1200,
            temperature=0.2,
        )
        logger.info(json.dumps({
            "event": "brief_slot",
            "model": observed.get("model"),
            "http_status": observed.get("http_status"),
            "stop_reason": observed.get("stop_reason"),
            "input_tokens": observed.get("input_tokens"),
            "output_tokens": observed.get("output_tokens"),
            "raw": (observed.get("text") or observed.get("error") or "")[:300],
        }))
        return observed.get("text") or ""

    assembly_ctx = {
        "date_label": date_label,
        "tape": tape,
        "sectors": sectors,
        "movers": movers,
        "levels": levels,
        "catalyst_bullets": catalysts,
        "as_of": as_of,
        "headlines": headlines,
        "lead_story": lead,
        **pack,
    }
    if recorder is not None:
        import copy

        from brief_preflight import write_fixture

        path = write_fixture(
            as_of,
            copy.deepcopy(assembly_ctx),
            lead_result.get("inputs") or {},
            data_stale=data_stale,
            guidance={str(m.get("ticker") or "").upper(): _guidance_descriptions(str(m.get("ticker") or "").upper()) for m in movers if m.get("ticker")},
        )
        logger.info("recorded brief fixture %s", path)
    floor = assemble_full(assembly_ctx, _slot_model, alert=_post, at=now if live else brief_clock.as_of_morning())
    try:
        from catalyst_cluster import finalize_brief
        floor = finalize_brief(floor, brief_clock.news_cutoff())
    except Exception as exc:
        logger.warning("catalyst finalize failed: %s", exc)
    gates = _apply_gates(floor, pack, lead, movers, session)
    _spell_iso_dates(floor)
    if gates["unrepaired"]:
        floor["hold_send"] = True
        _post(f"BRIEF GATE HELD {date_label}: {', '.join(gates['unrepaired'])}")
    if preflight_failures:
        floor["hold_send"] = True
    sections = floor["sections"]
    if floor.get("tape"):
        tape = floor["tape"]
    for note in floor.get("alerts") or []:
        logger.warning("%s", note)
        try:
            from brief_build_alert import _slack
            _slack(note)
        except Exception as exc:
            logger.warning("skeleton alert not posted: %s", exc)
    movers = floor["movers"]
    headlines = floor["headlines"]
    assembly = floor["assembly"]
    section_outcomes = floor["section_outcomes"]
    brief_sources = floor["brief_sources"]
    scenarios = floor.get("scenarios") or []
    slack_line = floor["slack"]
    brief_sources = dict(brief_sources or {})
    if preflight_failures:
        brief_sources["fixture_failures"] = preflight_failures
        slack_line = (slack_line or "") + f"\nBRIEF PREFLIGHT {as_of} fail"
    brief_sources["gates"] = {"codes": gates["codes"], "repairs": gates["repairs"], "unrepaired": gates["unrepaired"]}
    brief_sources["headline_evergreen_dropped"] = gates["headline_dropped"]
    brief_sources["stale_reasons"] = stale_reasons
    brief_sources["opening_head"] = floor.get("opening_head") or []
    brief_sources["lead_story"] = _lead_public(lead)
    brief_sources["lead_clusters"] = lead_result.get("clusters")
    brief_sources["preflight"] = "fail" if preflight_failures else ("pass" if not brief_clock.is_test() else "skipped")
    brief_sources["clock"] = {"asOf": as_of, "clock": now.isoformat(), "live": live, "test": brief_clock.is_test()}
    if gates["unrepaired"] or preflight_failures:
        brief_sources["hold_send"] = True
    logger.info(json.dumps({"event": "brief_sources", "asOf": date_label, **brief_sources}, default=str))

    preheader = floor.get("preheader") or (
        "Your morning market brief and the levels that matter today"
    )

    logger.info("daily brief build finished in %.1fs", time.monotonic() - started)
    return {
        "brand": {"name": "Options Plunge", "app_url": "https://optionsplunge.com/dashboard"},
        "date_label": date_label,
        "preheader": preheader,
        "tape": tape,
        "sections": sections,
        "sectors": sectors,
        "movers": movers,
        "levels": levels,
        "catalyst_bullets": catalysts,
        "headlines": headlines,
        "scenarios": scenarios,
        "data_stale": data_stale,
        "assembly": assembly,
        "section_outcomes": section_outcomes,
        "brief_sources": brief_sources,
        "slack_line": slack_line,
        "hold_send": bool(floor.get("hold_send")),
        "context_pack": floor.get("context_pack"),
        "context_sentences": floor.get("context_sentences"),
        "unsubscribe_url": "https://optionsplunge.com/market_brief",
        "preferences_url": "https://optionsplunge.com/settings",
        "generated_at": now.strftime("%Y-%m-%d %H:%M ET"),
        "subject": f"Options Plunge — Morning Brief — {date_label}",
        "test": brief_clock.is_test(),
    }


def _prices_from_bars(today_map: Dict[str, Any], yest_map: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    """The prior session's closes, for a replay. A replay has no live quote and no VIX."""
    prices: Dict[str, Dict[str, float]] = {}
    for sym in ("SPY", "QQQ", "IWM"):
        today, yest = (today_map or {}).get(sym), (yest_map or {}).get(sym)
        try:
            close, prev = float(today["c"]), float(yest["c"])
        except (TypeError, KeyError, ValueError):
            continue
        if close > 0 and prev > 0:
            prices[sym.lower()] = {"current_price": close, "change_percent": (close / prev - 1) * 100}
    return prices


_META_CACHE: Dict[str, Any] = {}


def _meta_for(tickers: List[str]) -> Dict[str, Any]:
    wanted = [t for t in tickers if t not in _META_CACHE]
    if wanted:
        try:
            from ticker_meta import get_ticker_meta

            _META_CACHE.update(get_ticker_meta(wanted))
        except Exception as exc:
            logger.warning("ticker meta lookup failed: %s", exc)
        for ticker in wanted:
            _META_CACHE.setdefault(ticker, None)
    return {t: _META_CACHE.get(t) for t in tickers}


def _lead_story(session: str, movers: List[Dict[str, Any]], bar_maps, *, weekday: str, recorder=None) -> Dict[str, Any]:
    """The dominant-story pass. Runs on every build; a failure is logged and the brief has no lead story."""
    import brief_clock
    import lead_story
    from catalyst_cluster import _as_utc, fetch_window, session_close
    from market_calendar import prior_session
    from movers_filter import is_real_operating_company

    today_map, yest_map = bar_maps
    if not today_map or not yest_map:
        return {"lead": None, "clusters": [], "error": "no session bars"}
    moves = lead_story.session_moves(today_map, yest_map)
    session_day = datetime.strptime(session, "%Y-%m-%d").date()
    start = _as_utc(session_close(prior_session(session_day)))

    def eligible(ticker: str) -> bool:
        if ticker in lead_story.ASSET_ETFS or ticker in lead_story.SECTOR_ETFS:
            return True
        meta = _meta_for([ticker]).get(ticker)
        return bool(meta and is_real_operating_company(meta))

    def company_of(ticker: str) -> str:
        meta = _META_CACHE.get(ticker)
        return str(getattr(meta, "name", "") or "")

    cutoff = brief_clock.news_cutoff().astimezone(timezone.utc)
    seeds = [str(m.get("ticker") or "").upper() for m in movers if m.get("ticker")]
    big = sorted(
        (t for t, m in moves.items() if abs(m["pct"]) >= lead_story.EXTRA_SEED_PCT and m["dv"] >= lead_story.EXTRA_SEED_DV),
        key=lambda t: -moves[t]["dv"],
    )
    _meta_for(big[:60])
    fetch = fetch_window
    if recorder is not None:
        fetch = recorder.fetch(fetch_window)
        eligible = recorder.wrap_eligible(eligible)
        company_of = recorder.wrap_company(company_of)
    try:
        result = lead_story.find_lead_story(
            session=session,
            window_start_utc=start,
            cutoff_utc=cutoff,
            baseline_start_utc=start - timedelta(days=7),
            weekday=weekday,
            moves=moves,
            seed_tickers=seeds,
            fetch=fetch,
            eligible=eligible,
            company_of=company_of,
        )
        if recorder is not None:
            relevant = set(seeds) | set(lead_story.ASSET_ETFS) | set(lead_story.SECTOR_ETFS) | set(recorder.eligible)
            for rows in recorder.fetches.values():
                for row in rows:
                    relevant.update(row.get("tickers") or [])
            moves = {t: v for t, v in moves.items() if t in relevant}
            result["inputs"] = {
                "session": session,
                "window_start_utc": start.isoformat(),
                "cutoff_utc": cutoff.isoformat(),
                "baseline_start_utc": (start - timedelta(days=7)).isoformat(),
                "weekday": weekday,
                "moves": moves,
                "seeds": seeds,
                "fetches": recorder.fetches,
                "eligible": recorder.eligible,
                "companies": recorder.companies,
            }
        return result
    except Exception as exc:
        logger.warning("lead story pass failed: %s", exc)
        return {"lead": None, "clusters": [], "error": str(exc)}


def _lead_public(lead: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What the send route needs to re-check the Opening and Headline 1."""
    if not lead:
        return None
    return {
        "sentence": lead["sentence"],
        "headline": lead["headline"],
        "article_title": lead["article_title"],
        "url": lead.get("url"),
        "named": lead["named"],
        "moves": lead["moves"],
        "group": lead["group"],
        "core": lead["core"],
        "related": lead.get("related") or [],
    }


def _guidance_descriptions(ticker: str) -> List[str]:
    """Descriptions of this window's articles where the ticker is a primary tag."""
    import brief_clock
    from catalyst_cluster import fetch_window

    cutoff = brief_clock.news_cutoff().astimezone(timezone.utc)
    try:
        rows, _meta = fetch_window(ticker, cutoff - timedelta(hours=40), cutoff)
    except Exception:
        return []
    return [a.description for a in rows if ticker in (a.tickers or [])[:2] and a.description]


def _guidance_for(ticker: str) -> Optional[str]:
    """A guidance clause from the same window's articles about this ticker, if one exists."""
    import move_words

    for description in _guidance_descriptions(ticker):
        line = move_words.guidance_sentence(description)
        if line:
            return line
    return None


def _apply_gates(floor: Dict[str, Any], pack: Dict[str, Any], lead, movers, session: str) -> Dict[str, Any]:
    import brief_gates
    from brief_facts import pin_percent

    as_of = str(pack.get("as_of") or "")
    moves: Dict[str, float] = {}
    for ticker, bars in (pack.get("bars") or {}).items():
        pinned = pin_percent(None, bars, as_of)
        if pinned.get("pct") is not None:
            moves[ticker] = float(pinned["pct"])
    for ticker, pct in ((lead or {}).get("moves") or {}).items():
        moves.setdefault(ticker, float(pct))
    companies = {str(m.get("ticker") or "").upper(): str(m.get("companyName") or "") for m in movers}
    index_sentence = floor.get("index_sentence") or ""
    weekday = datetime.strptime(session, "%Y-%m-%d").strftime("%A")
    try:
        return brief_gates.apply(
            floor,
            moves=moves,
            lead=lead,
            index_sentence=index_sentence,
            weekday=weekday,
            companies=companies,
            guidance_for=_guidance_for,
            no_catalyst=brief_gates.no_catalyst_tickers(movers),
            premarket_sentence=floor.get("premarket_sentence") or "",
        )
    except Exception as exc:
        logger.exception("brief gates failed")
        return {"codes": ["gates_crashed"], "repairs": {}, "unrepaired": [f"gates_crashed: {exc}"], "headline_dropped": []}


if __name__ == "__main__":
    import json

    logging.basicConfig(level=logging.INFO)
    ctx = build_daily_brief()
    print(
        json.dumps(
            {
                k: (v[:200] + "…" if isinstance(v, str) and len(v) > 200 else v)
                for k, v in ctx.items()
                if k != "sections"
            },
            indent=2,
            default=str,
        )
    )


def _spell_iso_dates(floor):
    """Spell ISO dates in the opening so a context line cannot fail render_qa."""
    import re
    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]

    def repl(match):
        month = int(match.group(2))
        day = int(match.group(3))
        name = months[month - 1] if 1 <= month <= 12 else match.group(2)
        return f"{name} {day}, {match.group(1)}"

    iso = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
    sections = floor.get("sections") or {}
    for key, value in list(sections.items()):
        if isinstance(value, str) and value:
            sections[key] = iso.sub(repl, value)
    if isinstance(floor.get("preheader"), str):
        floor["preheader"] = iso.sub(repl, floor["preheader"])
    for mover in floor.get("movers") or []:
        for field in ("why", "companyName", "windowLabel"):
            if isinstance(mover.get(field), str):
                mover[field] = iso.sub(repl, mover[field])
    for item in floor.get("headlines") or []:
        for field in ("headline", "summary"):
            if isinstance(item.get(field), str):
                item[field] = iso.sub(repl, item[field])
    for scenario in floor.get("scenarios") or []:
        if isinstance(scenario.get("condition"), str):
            scenario["condition"] = iso.sub(repl, scenario["condition"])
