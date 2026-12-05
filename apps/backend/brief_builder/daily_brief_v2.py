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
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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


def _fetch_session_internals(now: datetime) -> Optional[Dict[str, Any]]:
    if not (os.getenv("MASSIVE_API_KEY") or os.getenv("POLYGON_API_KEY")):
        return None
    try:
        from market_internals import get_market_internals

        return get_market_internals(session_date=_session_date_for_brief(now))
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


def _headlines_feed(limit: int = 8) -> List[Dict[str, str]]:
    try:
        raw = filter_market_headlines(_real_market_news()) or []
    except Exception as e:
        logger.warning("headline fetch failed: %s", e)
        return []

    cutoff = datetime.now(tz=NY) - timedelta(hours=24)
    fresh: List[Dict[str, Any]] = []
    for h in raw:
        title = (h.get("headline") or "").strip()
        if not title:
            continue
        dt = _headline_dt(h)
        if dt is not None and dt < cutoff:
            continue
        fresh.append(h)

    # Only suppress headlines used on PREVIOUS days. Keying by day makes the
    # build idempotent: a preview, a retry, or a second run in the same
    # session picks the same articles instead of consuming them and leaving
    # the real send with nothing.
    today = datetime.now(tz=NY).date().isoformat()
    history: Dict[str, List[str]] = {}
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

    try:
        _HEADLINE_SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        history[today] = [hid for h in chosen if (hid := _headline_id(h))]
        cutoff = (datetime.now(tz=NY) - timedelta(days=_HEADLINE_HISTORY_DAYS)).date().isoformat()
        history = {day: ids for day, ids in history.items() if day >= cutoff}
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
        out.append(row)
    return out


def _today_catalysts(now: datetime) -> List[Dict[str, str]]:
    cats = []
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


def _levels_from_pivots(now=None, references=None) -> Dict[str, Any]:
    """Pivots from the last completed session, then labelled against the tape price."""
    from brief_facts import classify_levels

    references = references or {}
    levels: Dict[str, Any] = {}
    for sym in ("SPY", "QQQ"):
        try:
            piv = _compute_daily_weekly_levels(sym, now)
        except Exception as e:
            logger.warning("daily pivots failed for %s: %s", sym, e)
            continue
        ds = list(piv.get("daily_supports") or [])
        dr = list(piv.get("daily_resistances") or [])
        raw = {}
        if len(ds) > 0:
            raw["S1"] = float(ds[0])
        if len(ds) > 1:
            raw["S2"] = float(ds[1])
        if len(dr) > 0:
            raw["R1"] = float(dr[0])
        if len(dr) > 1:
            raw["R2"] = float(dr[1])
        if not raw:
            continue
        ref = references.get(sym)
        if ref:
            placed = classify_levels(raw, ref)
            if placed.get("level_side_wrong"):
                logger.warning(
                    "level_side_wrong %s %s vs reference %.2f — reclassified",
                    sym, placed["level_side_wrong"], ref,
                )
            support, support2 = placed["support"], placed["support2"]
            resistance, resistance2 = placed["resistance"], placed["resistance2"]
        else:
            support = raw.get("S1")
            support2 = raw.get("S2")
            resistance = raw.get("R1")
            resistance2 = raw.get("R2")
        if support is None or resistance is None:
            logger.warning("levels for %s omitted: a side had no price beyond the reference", sym)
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

    started = time.monotonic()
    override = os.getenv("BRIEF_AS_OF", "").strip()
    if override:
        now = datetime.strptime(override, "%Y-%m-%d").replace(tzinfo=NY)
    else:
        now = datetime.now(tz=NY)
    date_label = _fmt_date_label(now)

    prices = fetch_stock_prices_strict()
    if not prices or not has_valid_price_data(prices):
        raise BriefDataUnavailable("Missing live price data for daily brief")

    data_stale = False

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
                logger.warning("tape %s has no percent — left out of the artifact", label)
            continue
        price = _spot(sym) if sym != "vix" else (
            f"{prices.get('vix', {}).get('current_price'):.2f}"
            if isinstance(prices.get("vix", {}).get("current_price"), (int, float))
            and prices.get("vix", {}).get("current_price")
            else "—"
        )
        tape.append({"symbol": label, "price": price, "pct": pct})

    internals = _fetch_session_internals(now)
    sectors = _sectors_from_internals(internals)
    if not sectors:
        data_stale = True

    movers: List[Dict[str, Any]] = []
    movers_context: Dict[str, Any] = {}
    try:
        from movers_filter import build_notable_movers

        movers = build_notable_movers(
            _session_date_for_brief(now), context_out=movers_context
        )
    except Exception as e:
        logger.warning("notable movers filter failed: %s", e)
        movers = []

    levels = _levels_from_pivots(now, {sym: _tape_reference(tape, sym) for sym in ("SPY", "QQQ")})
    if not levels:
        levels = _levels_from_expected_range(prices)
        data_stale = True

    catalysts = _today_catalysts(now)
    headlines = _headlines_feed()
    if not headlines:
        data_stale = True

    feed = _build_feed(
        date_label, tape, sectors, movers, levels, catalysts, headlines, internals,
        breadth_regime=movers_context.get("breadth_regime", "unknown"),
    )
    allowed = _allowed_tickers(tape, sectors, movers)
    # Headlines may mention names — allow any cashtag already in movers/tape only (strict).
    from brief_full import assemble_full
    from brief_pack import build_fact_pack

    pack = build_fact_pack(now.strftime("%Y-%m-%d"), movers)

    def _post(note: str) -> None:
        logger.warning("%s", note)
        try:
            from brief_build_alert import _slack
            _slack(note)
        except Exception as exc:
            logger.warning("brief alert not posted: %s", exc)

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

    floor = assemble_full({
        "date_label": date_label,
        "tape": tape,
        "sectors": sectors,
        "movers": movers,
        "levels": levels,
        "catalyst_bullets": catalysts,
        "as_of": now.strftime("%Y-%m-%d"),
        "headlines": headlines,
        **pack,
    }, _slot_model, alert=_post)
    try:
        from catalyst_cluster import finalize_brief
        floor = finalize_brief(floor, now)
        _spell_iso_dates(floor)
    except Exception as exc:
        logger.warning("catalyst finalize failed: %s", exc)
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
    try:
        from catalyst_cluster import run_fixtures
        fixture_failures = run_fixtures()
    except Exception as exc:
        fixture_failures = [f"fixture runner: {exc}"]
    if fixture_failures:
        note = "BRIEF FIXTURE FAILED\n" + "\n".join(fixture_failures)
        logger.warning("%s", note)
        floor["hold_send"] = True
        slack_line = (slack_line or "") + "\n" + note
        brief_sources = dict(brief_sources or {})
        brief_sources["fixture_failures"] = fixture_failures
        try:
            from brief_build_alert import _slack
            _slack(note)
        except Exception as exc:
            logger.warning("fixture alert failed: %s", exc)
    logger.info(json.dumps({"event": "brief_sources", "asOf": date_label, **brief_sources}))

    preheader = (sections["opening_bias"][:120] if sections["opening_bias"] else "") or (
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
    }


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

    sections = floor.get("sections") or {}
    for key, value in list(sections.items()):
        if isinstance(value, str) and value:
            sections[key] = re.sub(r"\b(20\d{2})-(\d{2})-(\d{2})\b", repl, value)
    if isinstance(floor.get("preheader"), str):
        floor["preheader"] = re.sub(r"\b(20\d{2})-(\d{2})-(\d{2})\b", repl, floor["preheader"])
