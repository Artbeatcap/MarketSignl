"""Factual morning-brief sections. No model call. Session numbers come from daily bars."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from brief_facts import (
    INDEX_SYMBOLS,
    pick_after_hours,
    pin_percent,
    prior_session_change,
    stated_percent,
    tape_window,
    title_qualifies,
    weekday_name,
)
from brief_context_wire import attach_context

NY = ZoneInfo("America/New_York")
INDEX_WEIGHTS = {
    "NVDA": 7.5, "AAPL": 7.0, "MSFT": 6.6, "AMZN": 3.8, "META": 2.6,
    "AVGO": 2.1, "GOOGL": 2.0, "TSLA": 1.7, "BRK.B": 1.6, "JPM": 1.4,
}
NO_CATALYST = "No confirmed catalyst in our feed."
TOP10 = ("NVDA", "AAPL", "MSFT", "AMZN", "META", "AVGO", "GOOGL", "TSLA", "BRK.B", "JPM")


def _calendar_when(raw: str, as_of: str) -> str:
    """Never print an ISO date. The same calendar day is today."""
    text = (raw or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[:10] == as_of:
        return "today"
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").strftime("%A")
        except ValueError:
            return "time TBA"
    return text or "time TBA"


def prior_weekday(date_label: str) -> str:
    names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    first = (date_label or "").split(",")[0].strip()
    try:
        index = names.index(first)
    except ValueError:
        return "the prior session"
    if index in (0, 6):
        return "Friday"
    return names[index - 1]


def _price_text(price: Any) -> str:
    if price in (None, "", "—"):
        return "—"
    text = str(price)
    if text.startswith("$"):
        return text
    try:
        return f"${float(text):,.2f}"
    except ValueError:
        return text


def _verb(value: Optional[float]) -> str:
    if value is None or value == 0:
        return "was unchanged"
    return "rose" if value > 0 else "fell"


def _abs_pct(value: Optional[float]) -> str:
    if value is None:
        return ""
    return f"{abs(value):.2f}"


def _signed(value: Optional[float]) -> str:
    if value is None:
        return ""
    return f"{value:+.2f}%"


def _as_of(ctx: Dict[str, Any]) -> str:
    explicit = str(ctx.get("as_of") or "")
    if len(explicit) >= 10:
        return explicit[:10]
    label = str(ctx.get("date_label") or "")
    try:
        return datetime.strptime(label, "%A, %B %d, %Y").date().isoformat()
    except ValueError:
        return ""


def _session_close_utc(session: str) -> str:
    """16:00 America/New_York on the session date, as UTC."""
    try:
        local = datetime.strptime(session, "%Y-%m-%d").replace(hour=16, tzinfo=NY)
    except ValueError:
        return ""
    return local.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")


def _news_start(as_of: str) -> str:
    try:
        cursor = datetime.strptime(as_of, "%Y-%m-%d").date()
    except ValueError:
        return ""
    cursor -= timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return f"{cursor.isoformat()}T02:30:00Z"


def _in_window(published: str, as_of: str) -> bool:
    start = _news_start(as_of)
    if not published or not start:
        return False
    return published >= start


def _weights(ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = list(ctx.get("weights") or [])
    if raw:
        return raw
    return [{"ticker": ticker, "weight": weight} for ticker, weight in INDEX_WEIGHTS.items()]


def _top10(ctx: Dict[str, Any]) -> List[str]:
    ranked = sorted(_weights(ctx), key=lambda row: float(row.get("weight") or 0), reverse=True)
    names = [str(row.get("ticker") or "").upper() for row in ranked if row.get("ticker")]
    return names[:10] or list(TOP10)


def build_skeleton(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Every section is non-empty when its facts exist. source is always skeleton."""
    as_of = _as_of(ctx)
    date_label = str(ctx.get("date_label") or "")
    bars = dict(ctx.get("bars") or {})
    quotes = list(ctx.get("quotes") or [])
    movers = list(ctx.get("movers") or [])
    sectors = list(ctx.get("sectors") or [])
    levels = dict(ctx.get("levels") or {})
    catalysts = list(ctx.get("catalyst_bullets") or [])
    headlines = list(ctx.get("headlines") or [])
    articles = list(ctx.get("articles") or [])
    sentences: List[Dict[str, Any]] = []
    pins: List[Dict[str, Any]] = []
    fact_values: Dict[str, str] = {}

    def add(section: str, text: str, keys: List[str], codes: Optional[List[str]] = None) -> str:
        sentences.append({
            "text": text, "source": "skeleton", "keys": keys, "codes": list(codes or []), "section": section,
        })
        return text

    index_rows = []
    session_day = ""
    for symbol in INDEX_SYMBOLS:
        stated = None
        for cell in ctx.get("tape") or []:
            if str(cell.get("symbol") or "").upper() == symbol and cell.get("prior_pct") is not None:
                stated = stated_percent(cell.get("prior_pct"))
        pinned = pin_percent(stated, bars.get(symbol) or [], as_of)
        if pinned["pct"] is None:
            change = prior_session_change(bars.get(symbol) or [], as_of)
            if change:
                pinned = {"pct": round(change["pct"], 2), "mismatch": False, "stated": stated, "session": change["session"], "close": change["close"]}
        if pinned.get("mismatch"):
            pins.append({"symbol": symbol, "stated": pinned.get("stated"), "pct": pinned["pct"], "field": "prior_pct"})
        if pinned.get("pct") is None:
            continue
        session_day = session_day or str(pinned.get("session") or "")
        index_rows.append({
            "symbol": symbol,
            "pct": pinned["pct"],
            "close": pinned.get("close"),
            "codes": ["facts_not_pinned"] if pinned.get("mismatch") else [],
        })
        fact_values[f"{symbol}.prior_pct"] = f"{pinned['pct']:+.2f}%"

    weekday = weekday_name(session_day) if session_day else prior_weekday(date_label)
    fact_values["weekday.prior"] = weekday
    if index_rows:
        bits = [f"${row['symbol']} {_verb(row['pct'])} {_abs_pct(row['pct'])}% {weekday}" for row in index_rows]
        if len(bits) == 1:
            opening_a = bits[0] + "."
        elif len(bits) == 2:
            opening_a = f"{bits[0]} and {bits[1]}."
        else:
            opening_a = f"{bits[0]}, {bits[1]} and {bits[2]}."
        codes = [code for row in index_rows for code in row["codes"]]
        opening_a = add("opening", opening_a, [f"{row['symbol']}.prior_pct" for row in index_rows], codes)
    else:
        opening_a = add("opening", f"The prior session was {weekday}.", [])

    lead_story = ctx.get("lead_story") or None
    opening_lead = ""
    if lead_story and lead_story.get("sentence"):
        keys = []
        for ticker, pct in (lead_story.get("moves") or {}).items():
            fact_values[f"{ticker}.prior_pct"] = f"{float(pct):+.2f}%"
            if ticker in (lead_story.get("named") or []):
                keys.append(f"{ticker}.prior_pct")
        fact_values["lead.headline"] = str(lead_story.get("headline") or "")
        opening_lead = add("opening", str(lead_story["sentence"]), keys + ["lead.headline"])

    window = tape_window(quotes, as_of)
    tape_cells: List[Dict[str, Any]] = []
    opening_b = ""
    if window["mode"] == "premarket":
        bits = []
        for cell in window["cells"]:
            if cell["pct"] is None:
                continue
            bits.append(f"${cell['symbol']} {_signed(cell['pct'])}")
            tape_cells.append({
                "symbol": cell["symbol"],
                "price": _price_text(cell.get("price")),
                "pct": round(cell["pct"], 2),
            })
            fact_values[f"{cell['symbol']}.pre_pct"] = _signed(cell["pct"])
        if bits and len(tape_cells) == len(INDEX_SYMBOLS):
            opening_b = add(
                "opening",
                f"Premarket as of {window['as_of_label']}: {', '.join(bits)}.",
                ["SPY.pre_pct", "QQQ.pre_pct", "IWM.pre_pct"],
            )
            tape_caption = f"Premarket as of {window['as_of_label']}"
        else:
            tape_cells = []
            tape_caption = f"{weekday}'s close"
    else:
        tape_caption = f"{weekday}'s close"
    if not tape_cells and not opening_b:
        opening_b = add("opening", "Premarket quotes: not yet available.", [])
    if not tape_cells:
        for row in index_rows:
            close = row.get("close")
            price = f"${close:,.2f}" if isinstance(close, (int, float)) else "—"
            tape_cells.append({"symbol": row["symbol"], "price": price, "pct": row["pct"]})

    story = None
    close_utc = _session_close_utc(session_day) if session_day else ""
    ranked_weights = sorted(_weights(ctx), key=lambda row: float(row.get("weight") or 0), reverse=True)[:25]
    published_before = str(ctx.get("published_before") or "")
    after = (
        pick_after_hours(
            articles, ranked_weights, session_close_utc=close_utc, published_before=published_before,
        )
        if close_utc else None
    )
    if after and after.get("earnings"):
        lead = f"${after['ticker']} reported quarterly results after {weekday}'s close. Headline: {after['title']}."
        if window["mode"] == "premarket":
            pre = fact_values.get(f"{after['ticker']}.pre_pct")
            if pre:
                lead += f" Premarket {pre}."
        opening_c = add("opening", lead, [f"{after['ticker']}.catalyst"])
        story = {"ticker": after["ticker"], "title": after["title"]}
        fact_values[f"{after['ticker']}.catalyst"] = after["title"]
    else:
        top10 = set(_top10(ctx))
        moved = []
        for ticker in top10:
            pinned = pin_percent(None, bars.get(ticker) or [], as_of)
            pct = pinned.get("pct")
            if pct is None or abs(pct) < 3:
                continue
            moved.append((abs(pct) * float(dict((r["ticker"], r["weight"]) for r in _weights(ctx)).get(ticker, 1)), ticker, pct))
        if moved:
            moved.sort(reverse=True)
            _score, ticker, pct = moved[0]
            title = _card_headline(ticker, "down" if pct < 0 else "up", articles, movers, as_of, published_before=published_before)
            lead = f"${ticker} {_verb(pct)} {_abs_pct(pct)}% {weekday}."
            if title:
                lead += f" Headline: {title}."
            opening_c = add("opening", lead, [f"{ticker}.prior_pct"])
            story = {"ticker": ticker, "title": title}
        elif after:
            opening_c = add("opening", f"${after['ticker']} after {weekday}'s close. Headline: {after['title']}.", [])
            story = {"ticker": after["ticker"], "title": after["title"]}
        else:
            opening_c = add("opening", f"No top-10 index weight moved 3% or more {weekday}.", [])

    spy = levels.get("spy") or levels.get("SPY") or {}
    if spy.get("support") and spy.get("resistance"):
        opening_d = add(
            "opening",
            f"$SPY first support {spy['support']}, first resistance {spy['resistance']}.",
            ["SPY.S1", "SPY.R1"],
        )
        fact_values["SPY.S1"] = str(spy["support"])
        fact_values["SPY.R1"] = str(spy["resistance"])
    else:
        opening_d = add("opening", "$SPY levels were not in the pack.", [])

    if lead_story and story and story.get("ticker") in (lead_story.get("group") or []) and opening_c:
        sentences[:] = [row for row in sentences if row["text"] != opening_c]
        opening_c = ""
    if lead_story:
        story = {"ticker": (lead_story.get("named") or [""])[0], "title": lead_story.get("article_title") or lead_story.get("headline")}
    opening = " ".join(part for part in (opening_a, opening_lead, opening_b, opening_c, opening_d) if part)

    sector_rows = []
    for row in sectors:
        etf = str(row.get("etf") or "").upper()
        pinned = pin_percent(stated_percent(row.get("pct")), bars.get(etf) or [], as_of)
        pct = pinned["pct"] if pinned.get("pct") is not None else stated_percent(row.get("pct"))
        if pct is None:
            continue
        if pinned.get("mismatch"):
            pins.append({"symbol": etf, "stated": pinned.get("stated"), "pct": pct, "field": "sector"})
        sector_rows.append({**row, "pct": round(pct, 2)})
    if sector_rows:
        up = [row for row in sector_rows if row["pct"] > 0]
        down = [row for row in sector_rows if row["pct"] < 0]
        best = max(sector_rows, key=lambda row: row["pct"])
        worst = min(sector_rows, key=lambda row: row["pct"])
        setup = add(
            "setup",
            f"{len(up)} sectors rose and {len(down)} fell. Best was {best['name']} ({best['etf']}) {_signed(best['pct'])}. Worst was {worst['name']} ({worst['etf']}) {_signed(worst['pct'])}.",
            ["sectors"],
        )
        fact_values["sectors.up"] = str(len(up))
        fact_values["sectors.down"] = str(len(down))
    else:
        setup = add("setup", "Sector changes were not in the pack.", [])

    weight_map = {str(row.get("ticker") or "").upper(): float(row.get("weight") or 0) for row in _weights(ctx)}
    contributors = []
    for ticker, weight in weight_map.items():
        if weight <= 0:
            continue
        pinned = pin_percent(None, bars.get(ticker) or [], as_of)
        if pinned.get("pct") is None:
            continue
        contributors.append((abs(pinned["pct"]) * weight, ticker, pinned["pct"]))
    contributors.sort(reverse=True)
    if contributors[:2]:
        bits = [f"${ticker} {_verb(pct)} {_abs_pct(pct)}%" for _score, ticker, pct in contributors[:2]]
        setup = setup + " " + add("setup", "Largest index names: " + " and ".join(bits) + ".", ["contributors"])

    cards = []
    for mover in movers:
        ticker = str(mover.get("ticker") or "").upper()
        if not ticker:
            continue
        stated = stated_percent(mover.get("pct"))
        window = str(mover.get("headlineWindow") or mover.get("window") or "")
        premarket_row = window == "premarket"
        if premarket_row:
            pinned = {"pct": stated, "mismatch": False, "stated": stated}
            pct = stated
        else:
            pinned = pin_percent(stated, bars.get(ticker) or [], as_of)
            pct = pinned.get("pct")
            if pct is None:
                pct = stated
        if pct is None:
            continue
        codes = []
        if not premarket_row and pinned.get("mismatch"):
            pins.append({"symbol": ticker, "stated": pinned.get("stated"), "pct": pct, "field": "card"})
            codes.append("facts_not_pinned")
        direction = "down" if pct < 0 else "up"
        company = str(mover.get("companyName") or mover.get("company") or "")
        headline = _card_headline(ticker, direction, articles, [mover], as_of, company, published_before)
        when = "premarket" if premarket_row else weekday
        line = f"${ticker} {_verb(pct)} {_abs_pct(pct)}% {when}."
        if mover.get("no_catalyst"):
            line += " " + NO_CATALYST
        elif headline:
            prefix = "Catalyst" if mover.get("catalyst_is_label") else "Headline"
            shown = headline[:1].upper() + headline[1:] if mover.get("catalyst_is_label") else headline
            if not shown.rstrip().endswith((".", "?", "!")):
                shown = shown.rstrip() + "."
            line += f" {prefix}: {shown}"
            fact_values[f"{ticker}.catalyst"] = headline
        else:
            line += " " + NO_CATALYST
        fact_values[f"{ticker}.prior_pct"] = f"{pct:+.2f}%"
        cards.append({
            "ticker": ticker,
            "text": add(f"card:{ticker}", line, [f"{ticker}.prior_pct"], codes),
            "company": company,
            "has_catalyst": bool(headline),
            "reasonUrl": mover.get("reasonUrl") or mover.get("url"),
        })

    if spy.get("support") and spy.get("resistance"):
        level_note = add(
            "levels",
            f"The line that matters: $SPY first support {spy['support']}, first resistance {spy['resistance']}.",
            ["SPY.S1", "SPY.R1"],
        )
    else:
        level_note = add("levels", "The line that matters was not in the pack.", [])

    if catalysts:
        event = catalysts[0]
        when = _calendar_when(str(event.get("date") or ""), as_of)
        if when == "today":
            watch_line = f"Next on the calendar: {event.get('event')} today."
        elif when == "time TBA":
            watch_line = f"Next on the calendar: {event.get('event')}, time TBA."
        else:
            watch_line = f"Next on the calendar: {event.get('event')} on {when}."
        watch = add("watch", watch_line, ["calendar"])
    else:
        watch = add("watch", "No high-importance event was on the calendar.", [])
    if spy.get("support"):
        risk = add("risk", f"The nearest support below is $SPY {spy['support']}.", ["SPY.S1"])
    else:
        risk = add("risk", "No SPY support level was in the pack.", [])

    ordered = list(headlines)
    if story and story.get("title") and not any(story["title"] in str(row.get("headline") or "") for row in ordered):
        ordered.insert(0, {"headline": story["title"], "summary": ""})
    if not ordered:
        ordered = [{"headline": "No headline cleared the feed window.", "summary": ""}]
    add("headlines", ordered[0]["headline"], ["headlines"])

    return {
        "sections": {
            "greeting": "",
            "opening_bias": opening,
            "session_setup_html": f"<p>{setup}</p>",
            "context_html": "",
            "key_level_note": level_note,
            "todays_watch_html": f"<p>{watch}</p>",
            "biggest_risk": risk,
            "signoff": "",
        },
        "cards": cards,
        "headlines": ordered,
        "sentences": sentences,
        "weekday": weekday,
        "tape": tape_cells,
        "tape_caption": tape_caption,
        "pins": pins,
        "fact_values": fact_values,
        "story": story,
        "lead": lead_story,
        "index_sentence": opening_a,
        "premarket_sentence": opening_b,
    }


def _card_headline(
    ticker: str,
    direction: str,
    articles: List[Dict[str, Any]],
    movers: List[Dict[str, Any]],
    as_of: str,
    company: str = "",
    published_before: str = "",
) -> Optional[str]:
    """Print the shared chooser's title. Do not pick a reason here."""
    del direction, articles, as_of, company, published_before
    for mover in movers:
        if str(mover.get("ticker") or "").upper() != ticker:
            continue
        if mover.get("no_catalyst"):
            return None
        if mover.get("catalyst_checked"):
            return str(mover.get("catalystTitle") or "").strip() or None
    return None


def _slot(slot_id: str, tickers: List[str], facts: Dict[str, str], *, catalyst: bool, names: List[str]) -> Dict[str, Any]:
    return {
        "id": slot_id,
        "allowed_tickers": tickers,
        "allowed_names": names,
        "has_catalyst": catalyst,
        "facts": facts,
        "values": facts,
    }


def tally_drops(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Slots dropped and every code on those slots. One slot can carry more than one code."""
    codes: Dict[str, int] = {}
    dropped = []
    kept = 0
    for item in items:
        if item.get("kept"):
            kept += 1
            continue
        row_codes = list(item.get("codes") or ["empty"])
        dropped.append({"slot": item.get("id"), "codes": row_codes})
        for code in row_codes:
            codes[code] = codes.get(code, 0) + 1
    slots_dropped = len(items) - kept
    return {
        "modelKept": kept,
        "slotsDropped": slots_dropped,
        "modelDropped": slots_dropped,
        "dropCodeHits": sum(codes.values()),
        "dropCodes": codes,
        "dropped": dropped,
    }


def assemble(ctx: Dict[str, Any], model: Any = None) -> Dict[str, Any]:
    """Skeleton plus optional one-sentence enrichments. A dropped sentence leaves the skeleton."""
    from brief_enrich import enrich_slots

    built = build_skeleton(ctx)
    weekday = built["weekday"]
    values = built["fact_values"]
    story = built.get("story") or {}
    story_ticker = str(story.get("ticker") or "")
    opening_facts = {key: values[key] for key in ("weekday.prior", "SPY.prior_pct", "QQQ.prior_pct", "IWM.prior_pct") if key in values}
    if story.get("title"):
        opening_facts[f"{story_ticker}.catalyst"] = story["title"]
    opening_names = ["spy", "qqq", "iwm", weekday.lower()]
    if story_ticker:
        opening_names.append(story_ticker.lower())
        company = next((card["company"] for card in built["cards"] if card["ticker"] == story_ticker), "")
        if company:
            opening_names.append(company.lower())
    slots: List[Dict[str, Any]] = [
        _slot(
            "opening_why",
            ["SPY", "QQQ", "IWM"] + ([story_ticker] if story_ticker else []),
            opening_facts,
            catalyst=bool(story.get("title")),
            names=opening_names,
        ),
        _slot("setup_read", ["SPY", "QQQ", "IWM"], {key: values[key] for key in ("weekday.prior", "sectors.up", "sectors.down") if key in values}, catalyst=False, names=[weekday.lower()]),
        _slot("risk_read", ["SPY"], {key: values[key] for key in ("SPY.S1", "weekday.prior") if key in values}, catalyst=False, names=[weekday.lower()]),
    ]
    for card in built["cards"]:
        ticker = card["ticker"]
        facts = {key: values[key] for key in (f"{ticker}.prior_pct", f"{ticker}.catalyst", "weekday.prior") if key in values}
        names = [weekday.lower(), ticker.lower()]
        if card.get("company"):
            names.append(str(card["company"]).lower())
        slots.append(_slot(f"mover_why:{ticker}", [ticker], facts, catalyst=bool(card.get("has_catalyst")), names=names))
    enriched = enrich_slots(slots, model)
    by_id = {item["id"]: item for item in enriched}
    if by_id.get("opening_why", {}).get("kept"):
        built["sections"]["opening_bias"] += " " + by_id["opening_why"]["text"]
    if by_id.get("setup_read", {}).get("kept"):
        built["sections"]["session_setup_html"] += f"<p>{by_id['setup_read']['text']}</p>"
    if by_id.get("risk_read", {}).get("kept"):
        built["sections"]["biggest_risk"] += " " + by_id["risk_read"]["text"]
    card_text = {card["ticker"]: card["text"] for card in built["cards"]}
    for item in enriched:
        if not str(item["id"]).startswith("mover_why:") or not item.get("kept"):
            continue
        ticker = str(item["id"]).split(":", 1)[1]
        card_text[ticker] = card_text.get(ticker, "") + " " + item["text"]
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
    outcomes = []
    for row in built["sentences"]:
        outcome = "skeleton"
        if "facts_not_pinned" in (row.get("codes") or []):
            outcome = "skeleton (pinned)"
        outcomes.append({"section": row["section"], "outcome": outcome})
    tally = tally_drops(enriched)
    empty = sum(1 for row in tally["dropped"] if "empty" in row["codes"])
    for item in enriched:
        if item.get("kept"):
            outcomes.append({"section": item["id"], "outcome": "skeleton+model"})
        else:
            codes = list(item.get("codes") or ["empty"])
            outcomes.append({"section": item["id"], "outcome": f"skeleton (model dropped: {','.join(codes)})"})
    sources = {
        "event": "brief_sources",
        "slots": len(enriched),
        "tape_caption": built["tape_caption"],
        **tally,
    }
    alerts = []
    as_of = _as_of(ctx)
    if built["pins"]:
        detail = ", ".join(
            f"{pin['symbol']} {pin['field']} {pin.get('stated')} vs {pin['pct']}" for pin in built["pins"]
        )
        alerts.append(f"BRIEF SKELETON CHECK FAILED {as_of}: facts_not_pinned {detail}")
    if enriched and empty > len(enriched) / 2:
        alerts.append(f"BRIEF SLOTS EMPTY {as_of}: {empty} of {len(enriched)} returned empty")

    # Context pack + rule sentences always. Topic/context_read model slots are optional.
    import os as _os
    disable_ctx_model = _os.getenv("BRIEF_CONTEXT_MODEL", "1") == "0"
    built = attach_context(built, ctx, model=None if disable_ctx_model else model, disable_model=disable_ctx_model)
    for row in built.get("context_sentences") or []:
        outcomes.append({"section": f"context:{row.get('id')}", "outcome": "rule"})
    if built.get("sections", {}).get("context_html"):
        outcomes.append({"section": "context_html", "outcome": "skeleton"})
    card_text = {card["ticker"]: card["text"] for card in built.get("cards") or []}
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

    slack = "BRIEF pass\n" + "\n".join(f"{row['section']}: {row['outcome']}" for row in outcomes)
    if built.get("context_slack"):
        slack = slack + "\n" + built["context_slack"]
    return {
        "sections": built["sections"],
        "movers": movers_out,
        "headlines": built["headlines"],
        "tape": built["tape"],
        "tape_caption": built["tape_caption"],
        "section_outcomes": outcomes,
        "brief_sources": sources,
        "slack": slack,
        "assembly": "skeleton",
        "alerts": alerts,
        "pins": built["pins"],
        "index_sentence": built.get("index_sentence") or "",
        "premarket_sentence": built.get("premarket_sentence") or "",
        "context_pack": built.get("context_pack"),
        "context_sentences": built.get("context_sentences"),
    }
