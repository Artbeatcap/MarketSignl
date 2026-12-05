"""Gates that run on the assembled brief, model-written or skeleton.

Each repairs what it can and reports a code. A code that is still present
after the repair holds the send.

- lead_story_missing: the Opening's first two sentences are the index move and
  the lead story; Headlines item 1 is the lead story's article.
- reason_contradicts_move / facts_not_pinned: every "$T verb X%" in the
  preheader, Opening, sections and cards agrees with the bars before asOf.
- A results word ("beat", "missed") on a card that moved the other way.
- headline_evergreen: advice and evergreen titles that name nothing in the brief.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import lead_story
import move_words

logger = logging.getLogger("brief_gates")

NO_CATALYST = "No confirmed catalyst in our feed."


def no_catalyst_tickers(movers: List[Dict[str, Any]]) -> set:
    """Source movers with no catalyst article: their card must say so."""
    return {
        str(m.get("ticker") or "").upper()
        for m in movers
        if str(m.get("why") or "").startswith(("No confirmed catalyst", "No catalyst"))
    }


PROSE_FIELDS = ("opening_bias", "session_setup_html", "context_html", "key_level_note", "todays_watch_html", "biggest_risk")


def _sentences(text: str) -> List[str]:
    return move_words.split_sentences(text)


def _mentions(text: str, token: str) -> bool:
    if not token or len(token) < 2:
        return False
    return bool(re.search(rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])", text or "", re.I))


def opening_has_lead(opening: str, lead: Dict[str, Any]) -> bool:
    """Every named ticker with its move, and the event, inside the first two sentences."""
    head = " ".join(_sentences(opening)[:2]) if opening else ""
    for ticker in lead.get("named") or []:
        if f"${ticker}" not in head:
            return False
    words = list(lead.get("core") or []) + [w for t in lead.get("named") or [] for w in lead_story.ASSET_ETFS.get(t, ())]
    title = str(lead.get("headline") or "").lower()
    return any(word.lower() in head.lower() for word in words) or (title and title[:40] in head.lower())


def place_lead(opening: str, index_sentence: str, lead_sentence: str, named: List[str]) -> str:
    """Index move first, lead story second, then the rest without repeating the lead tickers."""
    rest = []
    for part in _sentences(opening):
        if part.strip() == index_sentence.strip() or part.strip() == lead_sentence.strip():
            continue
        if part.lstrip().startswith("$SPY") and re.search(r"\$QQQ|\$IWM", part) and index_sentence:
            continue
        if any(f"${t}" in part for t in named) and lead_sentence:
            continue
        rest.append(part)
    return " ".join([s for s in (index_sentence, lead_sentence) if s] + rest).strip()


def opening_head(index_sentence: str, lead_sentence: str, premarket_sentence: str) -> List[str]:
    """The Opening's fixed first sentences: index moves, lead story, premarket line."""
    return [s.strip() for s in (index_sentence, lead_sentence, premarket_sentence) if s and s.strip()]


_RESTATES_INDEX = re.compile(r"\bSPY\b.*\b(QQQ|IWM)\b", re.I)


def place_head(opening: str, head: List[str], named: List[str]) -> str:
    """Head first, then the rest minus anything that restates it."""
    rest = []
    for part in _sentences(opening):
        text = part.strip()
        if text in head or text.startswith(("Lead story", "Premarket")):
            continue
        if _RESTATES_INDEX.search(text) and re.search(r"\d+(?:\.\d+)?%", text):
            continue
        if any(f"${t}" in text for t in named):
            continue
        rest.append(text)
    return " ".join(head + rest).strip()


def drop_evergreen(headlines: List[Dict[str, Any]], tickers: List[str], companies: Dict[str, str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    tokens = set()
    for ticker in tickers:
        tokens.add(ticker.upper())
        for word in re.split(r"[\s,.]+", companies.get(ticker.upper(), "")):
            if len(word) >= 4 and word.lower() not in {"inc", "corp", "class", "common", "stock", "holdings", "company"}:
                tokens.add(word)
    kept, dropped = [], []
    for item in headlines:
        title = str(item.get("headline") or "")
        if lead_story.is_evergreen(title) and not any(_mentions(title, token) for token in tokens):
            dropped.append(title)
            continue
        kept.append(item)
    return kept, dropped


def _card_pct(mover: Dict[str, Any]) -> Optional[float]:
    try:
        return float(str(mover.get("pct") or "").replace("%", "").replace("+", ""))
    except ValueError:
        return None


def apply(
    floor: Dict[str, Any],
    *,
    moves: Dict[str, float],
    lead: Optional[Dict[str, Any]],
    index_sentence: str,
    weekday: str,
    companies: Dict[str, str],
    guidance_for: Callable[[str], Optional[str]] = lambda _ticker: None,
    no_catalyst: Optional[set] = None,
    premarket_sentence: str = "",
) -> Dict[str, Any]:
    """Mutates floor. Returns {"codes": [...], "repairs": {...}, "unrepaired": [...], "headline_dropped": [...]}."""
    sections = floor.setdefault("sections", {})
    repairs: Dict[str, int] = {}
    unrepaired: List[str] = []

    def bump(code: str, n: int = 1) -> None:
        if n:
            repairs[code] = repairs.get(code, 0) + n

    opening = str(sections.get("opening_bias") or "")
    if index_sentence and "$SPY" not in " ".join(_sentences(opening)[:1]):
        opening = place_lead(opening, index_sentence, "", [])
        bump("opening_index_missing")
    if lead:
        if not opening_has_lead(opening, lead):
            opening = place_lead(opening, index_sentence, lead["sentence"], list(lead.get("named") or []))
            bump("lead_story_missing")
        if not opening_has_lead(opening, lead):
            unrepaired.append("lead_story_missing")
    head = opening_head(index_sentence, (lead or {}).get("sentence") or "", premarket_sentence)
    if head and not opening.startswith(" ".join(head)):
        opening = place_head(opening, head, list((lead or {}).get("named") or []))
        bump("opening_head_order")
    if head and not opening.startswith(" ".join(head)):
        unrepaired.append("opening_head_order")
    floor["opening_head"] = head
    sections["opening_bias"] = opening

    for field in PROSE_FIELDS:
        value = sections.get(field)
        if not isinstance(value, str) or not value:
            continue
        fixed, counts = move_words.repair(value, moves)
        for code, n in counts.items():
            bump(code, n)
        sections[field] = fixed
        if move_words.find(fixed, moves):
            unrepaired.append(f"{move_words.CODE}:{field}")

    for scenario in floor.get("scenarios") or []:
        condition = str(scenario.get("condition") or "")
        fixed, counts = move_words.repair(condition, moves)
        for code, n in counts.items():
            bump(code, n)
        scenario["condition"] = fixed

    movers = list(floor.get("movers") or [])
    if lead:
        movers, card = lead_story.group_card(lead, movers)
        if card:
            bump("lead_story_grouped", len(card.get("groupTickers") or []))
    for mover in movers:
        ticker = str(mover.get("ticker") or "").upper()
        why = str(mover.get("why") or "")
        pct = moves.get(ticker, _card_pct(mover))
        if mover.get("window") == "premarket":
            continue
        if mover.get("groupTickers"):
            fixed, counts = move_words.repair(why, moves)
        else:
            fixed, counts = move_words.repair(why, moves, default_subject=ticker)
        for code, n in counts.items():
            bump(code, n)
        if not mover.get("groupTickers") and move_words.card_contradicts(fixed, pct):
            fixed = move_words.card_reason(ticker, pct, weekday, guidance_for(ticker))
            bump(move_words.CODE)
        if not mover.get("groupTickers") and ticker in (no_catalyst or ()) and NO_CATALYST not in fixed and pct is not None:
            fixed = f"${ticker} {'rose' if pct > 0 else 'fell'} {abs(pct):.2f}% {weekday}. {NO_CATALYST}"
            bump("no_catalyst_restored")
        mover["why"] = fixed
        if move_words.find(fixed, moves, None if mover.get("groupTickers") else ticker):
            unrepaired.append(f"{move_words.CODE}:card:{ticker}")
    floor["movers"] = movers

    headlines = list(floor.get("headlines") or [])
    sourceless = [h for h in headlines if not h.get("url")]
    if sourceless:
        headlines = [h for h in headlines if h.get("url")]
        bump("headline_no_source", len(sourceless))
    if lead:
        first = {"headline": lead["article_title"], "summary": lead.get("summary") or ""}
        if lead.get("url"):
            first["url"] = lead["url"]
        if not headlines or headlines[0].get("headline") != first["headline"]:
            headlines = [first] + [h for h in headlines if h.get("headline") != first["headline"]]
            bump("lead_story_not_first_headline")
        present = {h.get("headline") for h in headlines}
        related = [dict(r) for r in lead.get("related") or [] if r.get("headline") not in present]
        headlines = headlines[:1] + related + headlines[1:]
    named = [str(m.get("ticker") or "").upper() for m in movers]
    named += list((lead or {}).get("named") or []) + list((lead or {}).get("group") or [])
    headlines, dropped = drop_evergreen(headlines, [t for t in named if t], companies)
    if dropped:
        bump("headline_evergreen", len(dropped))
    floor["headlines"] = headlines

    preheader = _preheader(sections.get("opening_bias") or "")
    floor["preheader"] = preheader
    if move_words.find(preheader, moves):
        unrepaired.append(f"{move_words.CODE}:preheader")

    from brief_enrich import BARE_KEY

    texts = [("preheader", preheader)] + [(f, str(sections.get(f) or "")) for f in PROSE_FIELDS]
    texts += [(f"card:{m.get('ticker')}", str(m.get("why") or "")) for m in movers]
    texts += [(f"scenario:{i}", str(s.get("condition") or "")) for i, s in enumerate(floor.get("scenarios") or [])]
    for field, text in texts:
        if "{{" in text or BARE_KEY.search(re.sub(r"<[^>]+>", " ", text)):
            unrepaired.append(f"fact_key_leak:{field}")

    codes = sorted(set(repairs) | {code.split(":", 1)[0] for code in unrepaired})
    return {"codes": codes, "repairs": repairs, "unrepaired": unrepaired, "headline_dropped": dropped}


def _preheader(opening: str, limit: int = 120) -> str:
    text = re.sub(r"<[^>]+>", "", opening or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    return (cut[:space] if space > 60 else cut).rstrip(",;: ") + "…"
