"""reason_contradicts_move: a direction word that disagrees with the sign of its move.

"rose" beside a negative move, or "fell" beside a positive one, is the Dec 4
defect ("$SPY rose -1.50%"). The repair rebuilds the verb from the sign. A
results word ("beat", "missed") on a card whose move went the other way is
replaced by the guidance line from the same article, else a plain statement.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

UP_WORDS = (
    "rose", "rises", "gained", "gains", "jumped", "jumps", "climbed", "climbs",
    "rallied", "rallies", "surged", "surges", "soared", "soars", "advanced", "advances",
)
DOWN_WORDS = (
    "fell", "falls", "slid", "slides", "dropped", "drops", "declined", "declines",
    "sank", "sinks", "slipped", "slips", "tumbled", "tumbles", "plunged", "plunges",
    "lost", "loses",
)
BEAT_WORDS = ("beat", "beats", "topped", "tops", "exceeded", "exceeds")
MISS_WORDS = ("missed", "misses", "fell short")
_PRESENT = {word for word in UP_WORDS + DOWN_WORDS if word.endswith("s") and word not in ("lost",)}

_VERB = "|".join(UP_WORDS + DOWN_WORDS)
_PAIR = re.compile(
    rf"\b(?P<verb>{_VERB})\b(?P<gap>\s+(?:by\s+|about\s+|nearly\s+|roughly\s+|almost\s+)?)"
    r"(?P<sign>[+\-\u2212]?)(?P<num>\d+(?:\.\d+)?)%",
    re.I,
)
_TICKER = re.compile(r"\$([A-Z]{1,6})\b")
_RESULTS_WORD = re.compile(
    r"\b(beat|beats|topped|tops|exceeded|exceeds|missed|misses|fell short)\b"
    r"|\b(above|ahead of|below|short of)\s+(?:the\s+)?(?:consensus|estimates?|expectations|forecasts?)\b",
    re.I,
)
_BEAT_PHRASE = ("above", "ahead of")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[$A-Z\"'(])")

CODE = "reason_contradicts_move"


def split_sentences(text: str) -> List[str]:
    return [part for part in _SENTENCE.split(text or "") if part.strip()]


PIN_CODE = "facts_not_pinned"
PIN_TOLERANCE = 0.02
_OTHER_WINDOW = re.compile(r"premarket|pre-market|overnight|after[- ]hours|year to date|this year|since\b|week\b", re.I)


def _sign_of(match: re.Match, subject: Optional[str], moves: Dict[str, float]) -> Optional[float]:
    if subject and subject in moves:
        return moves[subject]
    if match.group("sign") in ("-", "\u2212"):
        return -float(match.group("num"))
    if match.group("sign") == "+":
        return float(match.group("num"))
    return None


def _pairs(sentence: str, default_subject: Optional[str]) -> List[Tuple[re.Match, Optional[str]]]:
    """Each verb-and-percent pair with its ticker: the nearest cashtag before it, not behind an earlier pair."""
    out = []
    floor = 0
    for match in _PAIR.finditer(sentence):
        subject = None
        for tag in _TICKER.finditer(sentence, floor, match.start()):
            subject = tag.group(1)
        if subject is None and floor == 0 and not _TICKER.search(sentence):
            subject = default_subject
        out.append((match, subject))
        floor = match.end()
    return out


def _is_up(verb: str) -> bool:
    return verb.lower() in UP_WORDS


def _check(match: re.Match, subject: Optional[str], moves: Dict[str, float]) -> Dict[str, bool]:
    value = _sign_of(match, subject, moves)
    written = float(match.group("num"))
    verb_wrong = value is not None and value != 0 and _is_up(match.group("verb")) != (value > 0)
    pin_wrong = subject in moves and abs(written - abs(moves[subject])) > PIN_TOLERANCE if subject else False
    return {"verb": verb_wrong, "pin": bool(pin_wrong), "value": value}


def find(text: str, moves: Dict[str, float], default_subject: Optional[str] = None) -> List[Dict[str, object]]:
    """Every verb-and-percent pair whose verb disagrees with the move's sign, or whose percent is off the bars."""
    issues = []
    for sentence in split_sentences(text):
        if _OTHER_WINDOW.search(sentence):
            continue
        for match, subject in _pairs(sentence, default_subject):
            result = _check(match, subject, moves)
            for kind, code in (("verb", CODE), ("pin", PIN_CODE)):
                if result[kind]:
                    issues.append({
                        "code": code,
                        "sentence": sentence,
                        "verb": match.group("verb"),
                        "ticker": subject,
                        "pct": result["value"],
                    })
    return issues


def _verb_for(value: float, original: str) -> str:
    present = original.lower() in _PRESENT
    word = ("rises" if present else "rose") if value > 0 else ("falls" if present else "fell")
    return word.capitalize() if original[:1].isupper() else word


def repair(text: str, moves: Dict[str, float], default_subject: Optional[str] = None) -> Tuple[str, Dict[str, int]]:
    """Rebuild each contradicting verb from the sign and each unpinned percent from the bars."""
    counts = {CODE: 0, PIN_CODE: 0}
    out = []
    for sentence in split_sentences(text):
        if _OTHER_WINDOW.search(sentence):
            out.append(sentence)
            continue
        pieces = []
        last = 0
        for match, subject in _pairs(sentence, default_subject):
            result = _check(match, subject, moves)
            value = result["value"]
            explicit_sign = match.group("sign") in ("-", "\u2212", "+")
            if not (result["verb"] or result["pin"] or (explicit_sign and value is not None)):
                continue
            counts[CODE] += int(result["verb"])
            counts[PIN_CODE] += int(result["pin"])
            number = abs(moves[subject]) if subject in moves else abs(value)
            verb = _verb_for(value, match.group("verb")) if value else match.group("verb")
            pieces.append(sentence[last:match.start()])
            pieces.append(f"{verb}{match.group('gap')}{number:.2f}%")
            last = match.end()
        pieces.append(sentence[last:])
        out.append("".join(pieces))
    if not (counts[CODE] or counts[PIN_CODE]):
        return text, counts
    return " ".join(out), counts


def card_contradicts(text: str, pct: Optional[float]) -> bool:
    """A results word on a card whose move went the other way, or a verb against the card's sign."""
    if pct is None or pct == 0:
        return False
    for match in _RESULTS_WORD.finditer(text or ""):
        if match.group(2):
            beat = match.group(2).lower() in _BEAT_PHRASE
        else:
            word = match.group(1).lower()
            beat = word in BEAT_WORDS
            if not beat and word not in MISS_WORDS:
                continue
        if beat and pct < 0:
            return True
        if not beat and pct > 0:
            return True
    return False


def card_reason(ticker: str, pct: float, weekday: str, guidance: Optional[str] = None) -> str:
    """The card text when the headline's results word contradicts the move."""
    verb = "rose" if pct > 0 else "fell"
    if guidance:
        return f"${ticker} {verb} {abs(pct):.2f}% {weekday}. Guidance: {guidance.strip().rstrip('.')}."
    noun = "rise" if pct > 0 else "drop"
    return f"Reported results; shares {verb} {abs(pct):.2f}%. No confirmed reason for the {noun} in our feed."


_GUIDANCE = re.compile(r"\b(guidance|outlook|forecast|full-year|fiscal (?:year|20\d\d)|expects)\b", re.I)


def guidance_sentence(description: str) -> Optional[str]:
    """The outlook clause alone: no results word and no percent, so it cannot read as a beat or a move."""
    for sentence in split_sentences(description or ""):
        for clause in re.split(r",\s+and\s+|;\s+|,\s+while\s+|\s+and\s+(?=the company\b)", sentence):
            clause = clause.strip().rstrip(".")
            if not _GUIDANCE.search(clause) or len(clause) > 160:
                continue
            if _RESULTS_WORD.search(clause) or re.search(r"\d", clause) or _PAIR.search(clause):
                continue
            return clause[:1].upper() + clause[1:] + "."
    return None
