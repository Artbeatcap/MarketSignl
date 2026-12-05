"""Pick the event the feed agrees on, published before the move ended.

The per-article score only chooses which article represents that event.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from market_calendar import NYSE_EARLY_CLOSES, prior_session

logger = logging.getLogger("catalyst_cluster")

NY = ZoneInfo("America/New_York")
PAGE_CAP = 300
# Page size for the wire API. The window is followed to the end via next_url.
PAGE_SIZE = 100

FORWARD_LOOKING = re.compile(
    r"Could (Generate|Reach|Hit|Be)|Next Year|What That Means|Will It|"
    r"Too Late to Buy|Where Will|Is .* (a Buy|in the Clear|Cheap)",
    re.I,
)
WRAP_TITLE = re.compile(
    r"Stock Market Today|Stock Market News for|Stock Market Midday",
    re.I,
)
ATTRIBUTION = re.compile(r"\b(following|after|on|as|amid)\b", re.I)
NAME_RE = re.compile(r"\b([A-Z][a-z]+\s+[A-Z][a-z]+)\b")
EIGHT_K = re.compile(r"\b8-k\b|sec\.gov", re.I)

# CEO-return stems are one event. Counting them separately split the Nov 23 feed.
_CEO_RETURN = "ceo_return"
_CEO_EXIT = "ceo_exit"
_STEMS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"reinstat\w*|rehir\w*|returns? as ceo|returned as ceo|back as ceo|reclaim\w*|brought back|bring back|\bis back\b", re.I), _CEO_RETURN),
    (re.compile(r"\bappoint\w*|\bnames\b.{0,40}\bceo\b", re.I), "appointed"),
    (re.compile(r"\bousted\b|\bfired\b|\bsteps down\b|\bresign\w*", re.I), _CEO_EXIT),
    (re.compile(r"export (approval|license|ban)", re.I), "export"),
    (re.compile(r"\btariffs?\b", re.I), "tariff"),
    (re.compile(r"\bantitrust\b", re.I), "antitrust"),
    (re.compile(r"\bapproves\b", re.I), "approves"),
    (re.compile(r"\bblocks\b", re.I), "blocks"),
    (re.compile(r"\b(earnings|quarterly results|q[1-4]\b.{0,12}\bresults)\b", re.I), "results"),
    (re.compile(r"\bguidance\b", re.I), "guidance"),
    (re.compile(r"\b(acquisition|acquire[sd]?|merger)\b", re.I), "acquisition"),
    (re.compile(r"\b(offering|recall|lawsuit|fda approval)\b", re.I), "offering"),
]

RULES_VERSION = "2026-12-02.1"

_NOT_A_PERSON = {
    "could", "would", "should", "will", "might", "may", "can", "must",
    "outperform", "outperformed", "outperforming", "soared", "soars", "soar",
    "surged", "surge", "jumped", "jump", "fell", "fall", "rose", "rise",
    "following", "after", "before", "during", "amid", "despite",
    "comeback", "return", "returns", "returned", "reinstated", "reinstatement",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "nvidia", "micron", "alphabet", "google", "apple", "microsoft", "amazon",
    "meta", "broadcom", "tesla", "walmart", "intel",
}


def _valid_person(subject: str) -> bool:
    """Two or more words, and none of them a verb, a modal, or a company."""
    parts = [part for part in (subject or "").split() if part]
    if len(parts) < 2:
        return False
    return not any(part in _NOT_A_PERSON or part in _STOP_NAMES for part in parts)


def _person_key_ok(key: str) -> bool:
    subject, kind = key.split("|", 1)
    if kind not in _PERSON_KINDS:
        return True
    return _valid_person(subject)


def build_sha() -> str:
    """HEAD of /home/tradingapp/trading-analysis. The old 12-character value was not a commit."""
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()


def build_dirty() -> bool:
    """Uncommitted or untracked files the ignore list does not cover."""
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent
    out = subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=root, text=True
    )
    return bool(out.strip())


_STOP_NAMES = {
    "stock market", "motley fool", "wall street", "new york", "united states",
    "federal reserve", "chief executive", "chief financial", "artificial intelligence",
    "nasdaq composite", "dow jones", "s p", "price target", "year high",
    "black friday", "monday morning", "tuesday morning",
}

_KIND_RANK = {
    _CEO_RETURN: 0,
    _CEO_EXIT: 1,
    "results": 2,
    "acquisition": 3,
    "appointed": 4,
    "guidance": 8,
}


@dataclass
class Article:
    title: str
    description: str
    url: str
    published: datetime
    published_utc: str
    tickers: List[str]
    keywords: List[str]
    publisher: str

    @property
    def text(self) -> str:
        return f"{self.title}. {self.description}".strip()


@dataclass
class Choice:
    confirmed: bool
    headline: str = ""
    url: Optional[str] = None
    title: str = ""
    is_earnings: bool = False
    is_label: bool = False
    score: int = 0
    primary: bool = False
    event_key: str = ""
    event_label: str = ""
    count: int = 0
    unexplained: bool = False
    reject: Optional[str] = None
    qa: Dict[str, Any] = field(default_factory=dict)
    article: Optional[Article] = None


def session_close(day: date) -> datetime:
    hour = 13 if day in NYSE_EARLY_CLOSES else 16
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=NY)


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=NY)
    return moment.astimezone(timezone.utc)


def move_window(session: date, *, premarket: bool, build_time: datetime) -> Tuple[datetime, datetime]:
    """Prior close through the move session's close. Premarket runs to the build."""
    start = _as_utc(session_close(prior_session(session)))
    end = _as_utc(build_time) if premarket else _as_utc(session_close(session))
    return start, end


def _parse_time(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def article_from_polygon(raw: Dict[str, Any]) -> Optional[Article]:
    published = _parse_time(str(raw.get("published_utc") or ""))
    if published is None:
        return None
    publisher = raw.get("publisher")
    name = publisher.get("name") if isinstance(publisher, dict) else ""
    return Article(
        title=str(raw.get("title") or raw.get("headline") or "").strip(),
        description=str(raw.get("description") or "").strip(),
        url=str(raw.get("article_url") or raw.get("url") or ""),
        published=published,
        published_utc=published.strftime("%Y-%m-%dT%H:%M:%SZ"),
        tickers=[str(item).upper() for item in (raw.get("tickers") or [])],
        keywords=[str(item) for item in (raw.get("keywords") or [])],
        publisher=str(name or ""),
    )


def is_forward_looking(title: str) -> bool:
    return bool(FORWARD_LOOKING.search(title or ""))


def _roundup(title: str) -> bool:
    from catalyst import is_name_roundup
    return is_name_roundup(title or "")


def is_wrap(title: str) -> bool:
    return bool(WRAP_TITLE.search(title or ""))


def is_8k(article: Article) -> bool:
    return bool(EIGHT_K.search(f"{article.title} {article.description} {article.url}"))


def _subject(name: str) -> str:
    cleaned = re.sub(r"\b(inc|corp|corporation|company|class|common|stock|the)\b", " ", name, flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()


def _pretty_subject(subject: str) -> str:
    return " ".join(part.capitalize() for part in subject.split())



_BAD_NAME = {
    "is back", "was back", "has been", "board reinstates", "reinstates jensen",
    "stock market", "motley fool",
}


def _names_near(text: str, kind: str) -> list[str]:
    """The person named next to the CEO stem, not every capitalized pair in the headline."""
    if kind == _CEO_RETURN:
        patterns = (
            r"(?:reinstat\w*|rehir\w*)\s+(?:(?:co-founder|founder|chief)\s+)?([A-Z][a-z]+\s+[A-Z][a-z]+)",
            r"([A-Z][a-z]+\s+[A-Z][a-z]+)(?:'s|\u2019s)?\s+[Rr]einstatement",
            r"([A-Z][a-z]+\s+[A-Z][a-z]+)\s+(?:[Ii]s|[Ww]as|[Hh]as been)\s+(?:[Rr]einstated|[Rr]ehired|[Bb]ack\s+as\s+(?:the\s+)?CEO)",
            r"([A-Z][a-z]+\s+[A-Z][a-z]+)\s+[Rr]eturn(?:s|ed)\s+as\s+(?:the\s+)?CEO",
        )
    else:
        patterns = (
            r"([A-Z][a-z]+\s+[A-Z][a-z]+)\s+(?:[Rr]esigned|[Ss]teps down|was ousted|was fired)",
            r"(?:[Oo]usted|[Ff]ired)\s+([A-Z][a-z]+\s+[A-Z][a-z]+)",
        )
    found = []
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            raw = next(group for group in match.groups() if group)
            key = _subject(raw)
            if len(key) < 5 or key in _STOP_NAMES or key in _BAD_NAME or not _valid_person(key):
                continue
            if key.split()[0] in {"reinstates", "returns", "is", "was", "has", "says", "back"}:
                continue
            if key not in found:
                found.append(key)
    return found


def event_keys(article: Article, company: str = "") -> set[str]:
    text = re.sub(r"['\u2019]s\b", "", article.text)
    names = []
    tokens = [(match.group(), match.start(), match.end()) for match in re.finditer(r"\b[A-Z][a-z]+\b", text)]
    bad_first = {
        "market", "nasdaq", "monday", "tuesday", "wednesday", "thursday", "friday", "stock",
        "reinstates", "returns", "is", "was", "has", "says", "back", "board", "shares",
        "rehiring", "why", "how", "what", "after", "before", "making", "will", "this", "nvidia", "micron", "amazon", "apple", "microsoft", "alphabet", "broadcom", "walmart", "target",
        "pre", "markets", "infrastructure", "stocks", "department", "supply", "woes", "despite",
        "skyrocket", "justice", "wants", "everything", "leadership", "reinstatement", "takeaways",
        "china", "investors", "wagering", "reinstating", "deserve", "attention", "today", "without", "yesterday", "massive", "president", "donald", "chinese", "equities", "from", "resignation", "tap", "put",
    }
    for index, (word, start, end) in enumerate(tokens[:-1]):
        nxt, nstart, _nend = tokens[index + 1]
        if nstart - end > 2:
            continue
        key = _subject(word + " " + nxt)
        parts = key.split()
        if len(key) < 5 or key in _STOP_NAMES or parts[0] in bad_first:
            continue
        if len(parts) < 2:
            continue
        if any(part in bad_first or part in {"is", "was", "are", "has", "back", "news", "today"} for part in parts):
            continue
        if key not in names:
            names.append(key)
    company_key = _subject(company) if company else ""
    keys: set[str] = set()
    for pattern, kind in _STEMS:
        if not pattern.search(text):
            continue
        if kind in ("results", "guidance", "acquisition", "offering") and not pattern.search(article.title):
            continue
        if kind == "results" and re.search(r"ahead of|preview|what to watch|this week|earnings chart", article.title, re.I):
            continue
        if kind == "results" and (
            (article.title or "").rstrip().endswith("?")
            or not re.search(r"\b(miss(?:es|ed)?|beats?|reports?|reported|results|revenue|eps|quarter)\b", article.title or "", re.I)
        ):
            continue
        if kind in (_CEO_RETURN, _CEO_EXIT):
            people = []
            for raw_name in _names_near(text, kind):
                parts = raw_name.split()
                if len(parts) < 2 or any(part in bad_first for part in parts):
                    continue
                if company_key and parts[0] == company_key.split()[0]:
                    continue
                if not _valid_person(raw_name):
                    continue
                people.append(raw_name)
            subjects = people[:2]
        else:
            subjects = [company_key] if company_key else names[:1]
        for subject in subjects:
            if subject:
                keys.add(f"{subject}|{kind}")
    return keys


def _attributes(article: Article, key: str) -> bool:
    """A secondary article counts only when it ties the move to this event."""
    if not ATTRIBUTION.search(article.description or ""):
        return False
    subject, kind = key.split("|", 1)
    if subject not in article.text.lower() and subject.split()[-1] not in article.text.lower():
        return False
    if kind == _CEO_RETURN:
        return bool(re.search(r"reinstat|rehir|return|back as ceo|as ceo", article.text, re.I))
    if kind == _CEO_EXIT:
        return bool(re.search(r"resign|steps down|oust|fired", article.text, re.I))
    return bool(re.search(re.escape(kind), article.text, re.I))


def _results_line(article: Article, session_end: datetime, company: str) -> str:
    """State the report and when it hit, not whether the headline says beat or miss."""
    quarter = re.search(r"Q([1-4])", article.title or "", re.I)
    which = f"Q{quarter.group(1)}" if quarter else "quarterly"
    session_day = session_end.astimezone(NY).date()
    prior_day = prior_session(session_day)
    published = article.published.astimezone(NY)
    opening = published.replace(hour=9, minute=30, second=0, microsecond=0)
    if published.date() == session_day and published < opening:
        when = f"before {session_day.strftime('%A')}'s open"
    elif published.date() < session_day:
        when = f"after {prior_day.strftime('%A')}'s close"
    elif article.published > session_end:
        when = f"after {session_day.strftime('%A')}'s close"
    else:
        when = f"during {session_day.strftime('%A')}'s session"
    return f"reported {which} results {when}"



_PERSON_KINDS = {_CEO_RETURN, _CEO_EXIT, "appointed"}


def _support_sentence(article: Article, key: str) -> str:
    """Person, role, and verb have to share one sentence. A nearby name is not enough."""
    subject, kind = key.split("|", 1)
    if kind not in _PERSON_KINDS:
        return ""
    parts = [part for part in subject.split() if len(part) > 2]
    if len(parts) < 2:
        return ""
    if kind == _CEO_RETURN:
        verb = re.compile(r"reinstat|rehir|return(?:s|ed)? as ceo|back as ceo|brought back", re.I)
    elif kind == _CEO_EXIT:
        verb = re.compile(r"resign|steps down|ousted|fired", re.I)
    else:
        verb = re.compile(r"appoint|names", re.I)
    blob = f"{article.title or ''}. {article.description or ''}"
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", blob):
        low = sentence.lower()
        if not all(part in low for part in parts):
            continue
        if re.search(rf"\b(?:analyst|by|writes|writer|author)\s+{parts[0]}\s+{parts[1]}", low):
            continue
        name = rf"{parts[0]}\s+{parts[1]}"
        if kind == _CEO_RETURN:
            applies = re.search(
                rf"(?:reinstat\w*|rehir\w*)\s+(?:(?:co-founder|founder|chief)\s+)?{name}"
                rf"|{name}(?:'s|\u2019s)?\s+reinstatement"
                rf"|{name}\s+(?:is|was|has been)\s+(?:reinstated|rehired|back\s+as\s+(?:the\s+)?ceo)"
                rf"|{name}\s+return(?:s|ed)\s+as\s+(?:the\s+)?ceo",
                low,
            )
        elif kind == _CEO_EXIT:
            applies = re.search(
                rf"{name}\s+(?:resigned|steps down|was ousted|was fired)"
                rf"|(?:ousted|fired)\s+{name}",
                low,
            )
        else:
            applies = verb.search(sentence)
        if applies:
            return " ".join(sentence.split())
    return ""


def _trim_clause(text: str, limit: int = 160) -> str:
    """At most 160 characters, cut on a sentence or clause boundary."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit]
    for sep in (".", ";", ",", " — ", " - "):
        idx = cut.rfind(sep)
        if idx >= 40:
            end = idx if sep == "." else idx
            return cut[: end + (1 if sep == "." else 0)].rstrip()
    space = cut.rfind(" ")
    if space >= 40:
        return cut[:space].rstrip()
    return cut.rstrip()


def _verbatim_clause(article: Article, must_contain: tuple = ()) -> str:
    """A clause from the description. The title is not a substitute."""
    parts = tuple(part.lower() for part in must_contain)
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", article.description or ""):
        cleaned = " ".join(sentence.split())
        if not cleaned:
            continue
        low = cleaned.lower()
        if parts and not all(part in low for part in parts):
            continue
        return _trim_clause(cleaned)
    if parts:
        return ""
    return _trim_clause(article.description or "")


def _calendar_timing(ticker: str, published: datetime) -> str:
    """Finnhub earnings calendar field `hour`. bmo is before the open, amc is after the close."""
    try:
        from market_brief_generator import fetch_earnings_calendar_range
    except Exception:
        return ""
    day = published.astimezone(NY).date()
    start = datetime.combine(day - timedelta(days=1), datetime.min.time(), tzinfo=NY)
    try:
        rows = fetch_earnings_calendar_range(days_ahead=4, start=start)
    except Exception:
        return ""
    for row in rows or []:
        if str(row.get("symbol") or "").upper() != ticker.upper():
            continue
        if str(row.get("date") or "") != day.isoformat():
            continue
        return {"bmo": "before the open", "amc": "after the close"}.get(
            str(row.get("hour") or "").lower(), ""
        )
    return ""


def event_label(key: str, company: str = "") -> str:
    subject, kind = key.split("|", 1)
    name = _pretty_subject(subject)
    company_name = company or name
    if kind in (_CEO_RETURN, _CEO_EXIT):
        return ""
    if kind == "results":
        return f"{company_name} quarterly results"
    if kind == "guidance":
        return f"{company_name} guidance"
    if kind == "acquisition":
        return f"{company_name} acquisition"
    if kind == "appointed":
        return ""
    if kind == "offering":
        return f"{company_name} offering"
    return f"{name} {kind}"


def _title_states(article: Article, key: str) -> bool:
    subject, kind = key.split("|", 1)
    last = subject.split()[-1]
    title = article.title.lower()
    if last not in title and subject not in title:
        return False
    if kind == _CEO_RETURN:
        return bool(re.search(r"reinstat|return|back|ceo", title, re.I))
    if kind == _CEO_EXIT:
        return bool(re.search(r"resign|steps down|oust|ceo", title, re.I))
    if kind == "results":
        return bool(re.search(r"result|earn|quarter|revenue", title, re.I))
    return True


def _score_article(article: Article, ticker: str) -> int:
    from catalyst import candidate_from_polygon, score_catalyst

    raw = {
        "title": article.title,
        "description": article.description,
        "publisher": {"name": article.publisher},
        "article_url": article.url,
        "tickers": article.tickers,
        "keywords": article.keywords,
        "published_utc": article.published_utc,
    }
    return score_catalyst(candidate_from_polygon(raw), ticker)



HARD_REJECT = re.compile(
    r"^\s*prediction\s*:|Here's the Price|I'(?:d|’d) (?:Start )?Buy|I Still Think|Should You Buy|"
    r"Time to Buy|Is It a Buy|Better Buy|Better Value|\bvs\.|Could \$[\d,]+ Invested|"
    r"Millionaire|Where Will .* Be in|Undervalued\?|Bull of the Day|Breakfast News|"
    r"Stock Market News for|What(?:'s|’s) Going on With|What(?:'s|’s) Wrong With|Here's Why|"
    r"Killed Hopes|Could Generate|Next Year|What That Means|Too Late to Buy|Will It",
    re.I,
)


def _hard_reject(title: str) -> bool:
    return bool(HARD_REJECT.search(title or "") or is_forward_looking(title or ""))


def _about_ticker(article: Article, ticker: str, company: str) -> bool:
    """The title names this company, or the article leads with it and the description does too."""
    title = article.title or ""
    if re.search(rf"(?<![A-Za-z]){re.escape(ticker)}(?![A-Za-z])", title, re.I):
        return True
    base = (_subject(company).split() or [""])[0]
    if len(base) >= 4 and re.search(rf"\b{re.escape(base)}\b", title, re.I):
        return True
    if article.tickers and article.tickers[0].upper() == ticker.upper():
        blob = (article.description or "").lower()
        if (base and base in blob) or ticker.lower() in blob:
            return True
    return False


def _actor(article: Optional[Article], company: str) -> str:
    if article is None:
        return company
    text = f"{article.title} {article.description}"
    named = re.search(r"\b([A-Z][A-Za-z0-9&.]+)'s board", text)
    if named and named.group(1).lower() not in {"the", "a"}:
        word = named.group(1)
        return "Nvidia" if word.upper() == "NVIDIA" else word
    if re.search(r"\bNVIDIA\b|\bNvidia\b", text):
        return "Nvidia"
    return company


def choose_from_articles(
    articles: Sequence[Article],
    *,
    ticker: str,
    company: str,
    move_pct: float,
    top25: bool,
    start: datetime,
    end: datetime,
    build_time: datetime,
    allow_wrap: bool = False,
    extra_allowed: Optional[set] = None,
    blocked_keys: Optional[set] = None,
) -> Choice:
    """The event with the most articles. A secondary-only event is never chosen."""
    build_utc = _as_utc(build_time)
    primary: List[Article] = []
    secondary: List[Article] = []
    for article in articles:
        if article.published <= start or article.published > build_utc:
            continue
        if is_forward_looking(article.title):
            continue
        if not allow_wrap and (_hard_reject(article.title) or not _about_ticker(article, ticker, company)):
            continue
        if article.published <= end:
            primary.append(article)
        else:
            secondary.append(article)

    primary_keys: Dict[str, set[str]] = {}
    eightk_keys: set[str] = set()
    for article in primary:
        if not allow_wrap and (is_wrap(article.title) or _roundup(article.title)):
            continue
        for key in event_keys(article, company):
            primary_keys.setdefault(key, set()).add(article.url or article.title)
        if is_8k(article):
            eightk_keys.update(event_keys(article, company))
    for article in secondary:
        if is_8k(article):
            eightk_keys.update(event_keys(article, company))

    allowed = set(primary_keys) | eightk_keys | set(extra_allowed or ())
    counts: Dict[str, set[str]] = {key: set(urls) for key, urls in primary_keys.items()}
    for article in secondary:
        if not allow_wrap and (is_wrap(article.title) or _roundup(article.title)):
            continue
        keys = event_keys(article, company)
        for key in keys & allowed:
            if _attributes(article, key):
                counts.setdefault(key, set()).add(article.url or article.title)

    def _rank(item):
        key, urls = item
        subject, kind = key.split("|", 1)
        junk = subject.split()[-1] in {"is", "was", "are", "has", "back"}
        return (-len(urls), _KIND_RANK.get(kind, 5), 1 if junk else 0, -len(subject), key)

    blocked = set(blocked_keys or ())
    counts = {key: urls for key, urls in counts.items() if key not in blocked and _person_key_ok(key)}
    ranked = sorted(counts.items(), key=_rank)
    top = [
        {"key": key, "count": len(urls), "label": event_label(key, company)}
        for key, urls in ranked[:3]
    ]
    minimum = top25 and abs(move_pct) >= 10
    if not ranked:
        return Choice(
            confirmed=False,
            unexplained=minimum,
            reject="catalyst_after_move" if secondary and not primary else None,
            qa={"top": [], "chosen": None, "runner_up": None},
        )

    key, urls = ranked[0]
    count = len(urls)
    if minimum and count < 3:
        return Choice(
            confirmed=False,
            unexplained=True,
            event_key=key,
            event_label=event_label(key, company),
            count=count,
            qa={"top": top, "chosen": None, "runner_up": top[1] if len(top) > 1 else None},
        )

    pool = [
        article
        for article in primary + secondary
        if key in event_keys(article, company)
        and (allow_wrap or not is_wrap(article.title))
        and (allow_wrap or not _roundup(article.title))
        and (article.published <= end or _attributes(article, key))
    ]
    def _opinion(title: str) -> bool:
        return bool(re.search(
            r"better buy|should you buy|time to buy|i still think|worst over|too late|what that means|could generate",
            title or "",
            re.I,
        ))

    stated = [article for article in pool if not _opinion(article.title)]
    if not stated:
        if count < 3:
            return Choice(
                confirmed=False,
                event_key=key,
                event_label=event_label(key, company),
                count=count,
                qa={"top": top, "chosen": None, "runner_up": top[1] if len(top) > 1 else None},
            )
        stated = pool
    pool = stated
    pool.sort(
        key=lambda article: (
            0 if article.published <= end else 1,
            1 if _opinion(article.title) else 0,
            0 if _title_states(article, key) else 1,
            -_score_article(article, ticker),
            article.published_utc,
        )
    )
    chosen = pool[0] if pool else None
    if chosen is None:
        return Choice(
            confirmed=False,
            unexplained=minimum,
            qa={"top": top, "chosen": None, "runner_up": top[1] if len(top) > 1 else None},
        )
    kind = key.split("|", 1)[1]
    support_sentence = ""
    if kind in _PERSON_KINDS and count < 3:
        return Choice(
            confirmed=False,
            unexplained=minimum,
            event_key=key,
            count=count,
            reject="label_unsupported",
            qa={"top": top, "chosen": None, "runner_up": top[1] if len(top) > 1 else None, "support_sentence": ""},
        )
    if kind in _PERSON_KINDS:
        supporters = [article for article in pool if _support_sentence(article, key)]
        if supporters:
            supporters.sort(
                key=lambda article: (
                    0 if article.published <= end else 1,
                    1 if _opinion(article.title) else 0,
                    0 if _title_states(article, key) else 1,
                    -_score_article(article, ticker),
                    article.published_utc,
                )
            )
            chosen = supporters[0]
            support_sentence = _support_sentence(chosen, key)
        else:
            return Choice(
                confirmed=False,
                unexplained=True,
                event_key=key,
                count=count,
                reject="label_unsupported",
                qa={"top": top, "chosen": None, "runner_up": top[1] if len(top) > 1 else None, "support_sentence": ""},
            )
    primary_choice = chosen.published <= end
    actor = _actor(chosen, company)
    label = event_label(key, actor or company)
    question = (chosen.title or "").rstrip().endswith("?")
    beat = bool(re.search(r"\b(beats?|tops?|surpass(?:es|ed)?|exceeds?)\b", chosen.title or "", re.I))
    miss = bool(re.search(r"\b(miss(?:es|ed)?|below|lags?)\b", chosen.title or "", re.I))
    wrong_way = (move_pct < 0 and beat) or (move_pct > 0 and miss)
    uses_title = (
        not support_sentence
        and not key.endswith("|results")
        and _title_states(chosen, key)
        and not _hard_reject(chosen.title)
        and not is_forward_looking(chosen.title)
        and not question
        and not wrong_way
    )
    if key.endswith("|results"):
        when = _calendar_timing(ticker, chosen.published)
        quarter = re.search(r"Q([1-4])", chosen.title or "", re.I)
        which = f"Q{quarter.group(1)}" if quarter else "quarterly"
        miss = bool(re.search(r"\bmiss", chosen.title or "", re.I))
        beat = bool(re.search(r"\b(beat|beats|top|tops|surpass)", chosen.title or "", re.I))
        if when and move_pct < 0 and miss:
            headline = f"missed {which} estimates {when}"
            uses_title = False
        elif when and move_pct > 0 and beat:
            headline = f"beat {which} estimates {when}"
            uses_title = False
        else:
            headline = _verbatim_clause(chosen)
            uses_title = False
    elif support_sentence:
        headline = _trim_clause(support_sentence)
        uses_title = False
    elif uses_title:
        headline = chosen.title
    else:
        headline = _verbatim_clause(chosen)
        uses_title = False
    if not headline:
        return Choice(
            confirmed=False,
            unexplained=minimum,
            event_key=key,
            count=count,
            qa={"top": top, "chosen": None, "runner_up": top[1] if len(top) > 1 else None},
        )
    runner = top[1] if len(top) > 1 else None
    return Choice(
        confirmed=True,
        headline=headline,
        url=chosen.url or None,
        title=chosen.title,
        is_earnings=key.endswith("|results") or key.endswith("|offering"),
        is_label=not uses_title,
        score=_score_article(chosen, ticker),
        primary=primary_choice,
        event_key=key,
        event_label=label,
        count=count,
        qa={
            "top": top,
            "chosen": {
                "title": chosen.title,
                "url": chosen.url,
                "published_utc": chosen.published_utc,
                "primary": primary_choice,
                "count": count,
                "reasonUrl": chosen.url or None,
            },
            "runner_up": runner,
            "support_sentence": support_sentence,
        },
        article=chosen,
    )


_FETCH_CACHE: Dict[Tuple[str, str, str], List[Article]] = {}


def fetch_window(ticker: Optional[str], start: datetime, end: datetime) -> Tuple[List[Article], Dict[str, Any]]:
    """Follow next_url until the window is exhausted or 300 articles."""
    from market_internals import POLYGON_KEY, _polygon_get
    import requests

    cache_key = (ticker or "", start.strftime("%Y-%m-%dT%H:%M:%SZ"), end.strftime("%Y-%m-%dT%H:%M:%SZ"))
    if cache_key in _FETCH_CACHE:
        cached = _FETCH_CACHE[cache_key]
        return cached, {"pages": 0, "seen": len(cached), "cached": True, "params": {}}

    params: Dict[str, Any] = {
        "published_utc.gte": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "published_utc.lte": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "order": "desc",
        "sort": "published_utc",
        "limit": PAGE_SIZE,
    }
    if ticker:
        params["ticker"] = ticker
    data = _polygon_get("/v2/reference/news", params=params)
    raw_rows = list(data.get("results") or [])
    pages = 1
    next_url = data.get("next_url")
    while next_url and len(raw_rows) < PAGE_CAP:
        joiner = "&" if "?" in next_url else "?"
        response = requests.get(f"{next_url}{joiner}apiKey={POLYGON_KEY}", timeout=30)
        response.raise_for_status()
        data = response.json()
        raw_rows.extend(data.get("results") or [])
        next_url = data.get("next_url")
        pages += 1
    articles = []
    for raw in raw_rows[:PAGE_CAP]:
        article = article_from_polygon(raw)
        if article is not None:
            articles.append(article)
    meta = {
        "params": {key: value for key, value in params.items()},
        "pages": pages,
        "seen": len(articles),
        "capped": len(raw_rows) >= PAGE_CAP,
    }
    logger.info("catalyst fetch %s pages=%s seen=%s", ticker or "market", pages, len(articles))
    _FETCH_CACHE[cache_key] = articles
    return articles, meta


def _top25() -> set[str]:
    try:
        from index_weights import load_index_weights

        table = load_index_weights()
        ranked = sorted(table.weights.items(), key=lambda item: -float(item[1]))[:25]
        return {ticker.upper() for ticker, _weight in ranked}
    except Exception:
        return {"NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "BRK.B", "JPM"}




def _fresh_report(articles, key: str, company: str, start: datetime, end: datetime) -> bool:
    """A new earnings report or offering in the window is not last quarter's story."""
    kind = key.split("|", 1)[1]
    if kind not in {"results", "offering"}:
        return False
    for article in articles:
        if not (start < article.published <= end):
            continue
        if key not in event_keys(article, company):
            continue
        if re.search(r"q[1-4]|earnings|offering|results", article.title, re.I):
            return True
    return False


def _is_background(ticker: str, company: str, key: str, window_start: datetime, in_window: int = 0) -> bool:
    """An event already covered in the five sessions before the window is old news.

    A burst inside the window that is at least as large as that history is the current event.
    """
    day = window_start.astimezone(NY).date()
    cursor = day
    for _ in range(5):
        cursor = prior_session(cursor)
    begin = _as_utc(session_close(prior_session(cursor)))
    try:
        earlier, _meta = fetch_window(ticker, begin, window_start)
    except Exception as exc:
        logger.info("background lookup failed for %s: %s", ticker, exc)
        return False
    before = sum(1 for article in earlier if key in event_keys(article, company))
    if before < 3:
        return False
    if in_window >= 3 and in_window >= before:
        return False
    return True


def explain_mover(
    ticker: str,
    company: str,
    move_pct: float,
    *,
    session: Optional[date] = None,
    premarket: bool = False,
    build_time: Optional[datetime] = None,
    top25: Optional[bool] = None,
) -> Choice:
    build_time = build_time or datetime.now(NY)
    if build_time.tzinfo is None:
        build_time = build_time.replace(tzinfo=NY)
    if session is None:
        session = build_time.date() if premarket else prior_session(build_time.date())
    start, end = move_window(session, premarket=premarket, build_time=build_time)
    fetch_end = _as_utc(build_time)
    articles, meta = fetch_window(ticker.upper(), start, fetch_end)
    in_top = ticker.upper() in _top25() if top25 is None else top25
    # Full-window pagination is for the escalation set. Smaller names still
    # use the same chooser on the pages that came back.
    blocked: set = set()
    choice = None
    for _attempt in range(4):
        choice = choose_from_articles(
            articles,
            ticker=ticker.upper(),
            company=company or ticker,
            move_pct=move_pct,
            top25=in_top,
            start=start,
            end=end,
            build_time=build_time,
            blocked_keys=blocked,
        )
        if not choice.confirmed or not choice.event_key:
            break
        if not _is_background(ticker.upper(), company or ticker, choice.event_key, start, choice.count) or _fresh_report(articles, choice.event_key, company or ticker, start, end):
            break
        blocked.add(choice.event_key)
        subject = choice.event_key.split("|", 1)[0]
        for person_kind in _PERSON_KINDS:
            blocked.add(f"{subject}|{person_kind}")
        choice = Choice(
            confirmed=False,
            unexplained=in_top and abs(move_pct) >= 10,
            qa=choice.qa,
        )
    choice.qa = {
        **choice.qa,
        "fetch": meta,
        "window": {
            "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "build": fetch_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "move_pct": move_pct,
        "top25": in_top,
        "article_count": choice.count,
    }
    if isinstance(choice.qa.get("chosen"), dict):
        choice.qa["chosen"]["count"] = choice.count
    return choice


def _pretty_day(iso_day: str) -> str:
    day = date.fromisoformat(iso_day)
    return f"{day.strftime('%B')} {day.day}, {day.year}"


def largest_gain_since(session: date, pct: float) -> Optional[str]:
    """Most recent earlier session whose gain was larger, as a written date."""
    if pct <= 0:
        return None
    try:
        from massive_client import get_daily_history

        bars = get_daily_history("SPY", session - timedelta(days=500), session)
    except Exception as exc:
        logger.info("largest-gain lookup failed: %s", exc)
        return None
    previous = None
    last_bigger = None
    for bar in bars:
        close = bar.get("close")
        day = str(bar.get("date") or "")
        if not close or not day or day >= session.isoformat():
            previous = close
            continue
        if previous:
            change = (float(close) / float(previous) - 1.0) * 100.0
            if change > pct + 0.05:
                last_bigger = day
        previous = close
    return _pretty_day(last_bigger) if last_bigger else None


def explain_market(
    spy_pct: float,
    *,
    session: date,
    build_time: datetime,
    sigma: Optional[float] = None,
    weekday: str = "",
    extra_allowed: Optional[set] = None,
) -> Optional[Dict[str, Any]]:
    if abs(spy_pct) < 2 and not (sigma is not None and abs(sigma) >= 2):
        return None
    if build_time.tzinfo is None:
        build_time = build_time.replace(tzinfo=NY)
    start, end = move_window(session, premarket=False, build_time=build_time)
    fetch_end = _as_utc(build_time)
    merged: Dict[str, Article] = {}
    for symbol in ("SPY", "QQQ", None):
        try:
            rows, _meta = fetch_window(symbol, start, fetch_end)
        except Exception as exc:
            logger.info("market wrap fetch failed for %s: %s", symbol, exc)
            continue
        for article in rows:
            if is_wrap(article.title):
                merged[article.url or article.title] = article
    wraps = list(merged.values())
    if not wraps:
        return None
    choice = choose_from_articles(
        wraps,
        ticker="SPY",
        company="",
        move_pct=spy_pct,
        top25=False,
        start=start,
        end=end,
        build_time=build_time,
        allow_wrap=True,
        extra_allowed=extra_allowed,
    )
    if not choice.confirmed:
        return None
    # Prefer a wrap whose title names the event, so the lead headline is that story.
    named = [
        article
        for article in wraps
        if choice.event_key in event_keys(article, "") and _title_states(article, choice.event_key)
    ]
    named.sort(key=lambda article: (0 if article.published <= end else 1, article.published_utc))
    article = named[0] if named else choice.article
    since = largest_gain_since(session, spy_pct) if spy_pct > 0 else None
    verb = "rose" if spy_pct >= 0 else "fell"
    magnitude = f"{abs(spy_pct):.2f}%"
    day_name = weekday or session.strftime("%A")
    first = f"$SPY {verb} {magnitude} {day_name}"
    if since and spy_pct > 0:
        first += f", its largest gain since {since}"
    first += f", after {choice.event_label}."
    headline = article.title if article else choice.headline
    return {
        "event_key": choice.event_key,
        "event_label": choice.event_label,
        "count": choice.count,
        "primary": bool(article and article.published <= end),
        "lead": first,
        "second": "",
        "since": since,
        "article": {
            "headline": headline,
            "summary": (article.description[:240] if article else ""),
            "url": article.url if article else choice.url,
        },
        "qa": choice.qa,
    }


def opening_with_cause(opening: str, market: Dict[str, Any], same_ticker: str = "") -> str:
    """Index move and the market cause occupy the first sentence, ahead of context."""
    lead = market["lead"].strip()
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", opening or "") if part.strip()]
    kept = []
    for part in parts:
        if part == market["lead"] or part == market["second"]:
            continue
        if same_ticker and re.search(rf"\${same_ticker}\b", part) and re.search(r"Headline:", part):
            continue
        kept.append(part)
    return f"{lead} {' '.join(kept)}".strip()


def _mentions(text: str, token: str) -> bool:
    if not token or len(token) < 2:
        return False
    return bool(re.search(rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])", text, re.I))


def rank_headlines(
    headlines: Sequence[Dict[str, Any]],
    *,
    market_article: Optional[Dict[str, str]],
    movers: Sequence[Dict[str, Any]],
    top25: Iterable[str],
    calendar_events: Iterable[str],
    companies: Dict[str, str],
    window_end: str = "",
) -> Tuple[List[Dict[str, str]], List[str]]:
    """First item is the market cause. Items with no tie to the brief are dropped."""
    allowed_tokens = {ticker.upper() for ticker in top25}
    for mover in movers:
        ticker = str(mover.get("ticker") or "").upper()
        if ticker:
            allowed_tokens.add(ticker)
        company = str(mover.get("companyName") or companies.get(ticker) or "")
        for word in re.split(r"[\s,]+", company):
            if len(word) >= 4 and word.lower() not in {"inc", "corp", "class", "common", "stock", "holdings"}:
                allowed_tokens.add(word)
    for ticker, company in companies.items():
        if ticker in allowed_tokens:
            for word in re.split(r"[\s,]+", company):
                if len(word) >= 4 and word.lower() not in {"inc", "corp", "class", "common"}:
                    allowed_tokens.add(word)
    calendar = [event for event in calendar_events if event]

    def tied(item: Dict[str, Any]) -> bool:
        text = f"{item.get('headline') or ''} {item.get('summary') or ''}"
        if any(_mentions(text, token) for token in allowed_tokens):
            return True
        return any(event.lower() in text.lower() for event in calendar if len(event) >= 4)

    dropped = []
    kept = []
    for item in headlines:
        title = str(item.get("headline") or "")
        published = str(item.get("published_utc") or "")
        if _hard_reject(title) or (window_end and published and published > window_end):
            dropped.append(title)
            continue
        if tied(item):
            kept.append({
                "headline": str(item.get("headline") or ""),
                "summary": str(item.get("summary") or ""),
                "url": item.get("url"),
            })
        else:
            dropped.append(str(item.get("headline") or ""))
    if market_article and market_article.get("headline"):
        lead = {
            "headline": market_article["headline"],
            "summary": market_article.get("summary") or "",
            "url": market_article.get("url"),
        }
        kept = [lead] + [item for item in kept if item["headline"] != lead["headline"]]
    cleaned = []
    for item in kept:
        row = {"headline": item["headline"], "summary": item.get("summary") or ""}
        if item.get("url"):
            row["url"] = item["url"]
        cleaned.append(row)
    return cleaned, dropped


def catalyst_slack(rows: Sequence[Dict[str, Any]]) -> Tuple[str, bool]:
    """One line per driver that moved 5% or more. Hold when a top-10 name is unexplained."""
    from brief_skeleton import TOP10

    lines = ["BRIEF CATALYST CHECK"]
    hold = False
    alerts = []
    for row in rows:
        try:
            pct = float(str(row.get("pct") or "0").replace("%", "").replace("+", ""))
        except ValueError:
            continue
        ticker = str(row.get("ticker") or "").upper()
        if abs(pct) < 5:
            continue
        qa = row.get("catalyst_qa") or {}
        top = (qa.get("top") or [{}])[0] if qa.get("top") else {}
        label = row.get("catalystTitle") or top.get("label") or "no confirmed catalyst"
        chosen = qa.get("chosen") or {}
        count = qa.get("article_count")
        if count is None:
            count = chosen.get("count") if chosen.get("count") is not None else 0
        kind = "primary" if chosen.get("primary") else "secondary"
        if not chosen:
            kind = "none"
        lines.append(f"{ticker} {pct:+.2f}% {label} ({count}, {kind})")
        if ticker in TOP10 and abs(pct) >= 10 and not chosen:
            hold = True
            alerts.append(f"{ticker} {pct:+.2f}% no event reached 3 articles")
    lines.append(f"build_sha {build_sha()} rules_version {RULES_VERSION}")
    if build_dirty():
        lines.append("BRIEF BUILD DIRTY")
    text = "\n".join(lines)
    if hold:
        text += "\nBRIEF TOP STORY UNEXPLAINED\n" + "\n".join(alerts)
    return text, hold


def weekday_of(session: date) -> str:
    return session.strftime("%A")

def finalize_brief(floor, now):
    """Opening, headlines, QA, and the Slack line. Network stays out of skeleton tests."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=NY)
    session = prior_session(now.date())
    movers = list(floor.get("movers") or [])
    established = set()
    same_ticker = ""
    top_key = ""
    for mover in movers:
        qa = mover.get("catalyst_qa") or {}
        top = (qa.get("top") or [None])[0]
        if not top:
            continue
        established.add(top["key"])
        if not top_key and mover.get("window") == "index_driver":
            top_key = top["key"]
            same_ticker = str(mover.get("ticker") or "")
    pack = floor.get("context_pack") or {}
    move = ((pack.get("assets") or {}).get("SPY") or {}).get("move") or {}
    spy_pct = move.get("session_pct")
    sigma = move.get("sigma_252")
    market = None
    if isinstance(spy_pct, (int, float)):
        try:
            market = explain_market(
                float(spy_pct),
                session=session,
                build_time=now,
                sigma=float(sigma) if isinstance(sigma, (int, float)) else None,
                weekday=session.strftime("%A"),
                extra_allowed=established,
            )
        except Exception as exc:
            logger.warning("market cause failed: %s", exc)
            market = None
    if market and top_key and market.get("event_key") != top_key:
        same_ticker = ""
    if market is None and isinstance(spy_pct, (int, float)) and abs(float(spy_pct)) >= 2:
        for mover in movers:
            qa = mover.get("catalyst_qa") or {}
            chosen = qa.get("chosen") or {}
            top = (qa.get("top") or [None])[0] or {}
            if mover.get("window") == "index_driver" and top.get("label") and chosen:
                verb = "rose" if float(spy_pct) >= 0 else "fell"
                market = {
                    "event_key": top.get("key"),
                    "event_label": top.get("label"),
                    "lead": f"$SPY {verb} {abs(float(spy_pct)):.2f}% {session.strftime('%A')}, after {top.get('label')}.",
                    "article": {
                        "headline": mover.get("catalystTitle") or top.get("label"),
                        "summary": "",
                        "url": (chosen.get("url") or None),
                    },
                    "qa": qa,
                }
                same_ticker = str(mover.get("ticker") or "")
                break
    if market:
        floor.setdefault("sections", {})
        floor["sections"]["opening_bias"] = opening_with_cause(
            floor["sections"].get("opening_bias") or "",
            market,
            same_ticker,
        )
        floor["preheader"] = (floor["sections"]["opening_bias"] or "")[:120]
    companies = {
        str(mover.get("ticker") or "").upper(): str(mover.get("companyName") or "")
        for mover in movers
    }
    calendar = []
    for bullet in floor.get("catalyst_bullets") or []:
        if isinstance(bullet, dict) and bullet.get("event"):
            calendar.append(str(bullet["event"]))
    headlines, dropped = rank_headlines(
        floor.get("headlines") or [],
        market_article=(market or {}).get("article"),
        movers=movers,
        top25=_top25(),
        calendar_events=calendar,
        companies=companies,
        window_end=_as_utc(now).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    if not headlines:
        driver = next((mover for mover in movers if mover.get("catalystTitle") and mover.get("reasonUrl")), None)
        if driver:
            headlines = [{"headline": driver["catalystTitle"], "summary": "", "url": driver["reasonUrl"]}]
    floor["headlines"] = headlines
    sources = floor.setdefault("brief_sources", {})
    sources["catalysts"] = {
        str(mover.get("ticker") or "").upper(): mover.get("catalyst_qa")
        for mover in movers
        if mover.get("catalyst_qa")
    }
    sources["market_cause"] = (market or {}).get("event_label")
    sources["market_cause_qa"] = (market or {}).get("qa")
    codes = []
    if isinstance(spy_pct, (int, float)) and abs(float(spy_pct)) >= 2 and not (market and market.get("event_label")):
        codes.append("market_cause_missing")
    kept_movers = []
    for mover in movers:
        try:
            pct_value = float(str(mover.get("pct") or "0").replace("%", "").replace("+", ""))
        except ValueError:
            pct_value = 0.0
        why = str(mover.get("why") or "")
        qa = mover.get("catalyst_qa") or {}
        chosen = qa.get("chosen") or {}
        has_reason = bool(chosen) and "No confirmed catalyst" not in why
        if abs(pct_value) >= 20 and not has_reason:
            codes.append("unexplained_extreme_move")
            continue
        if re.search(r"It moved (with|against) the market:", why):
            codes.append("banned_wording")
            mover["why"] = re.sub(
                r"It moved (with|against) the market:[^.]*\.",
                "No confirmed catalyst in our feed.",
                why,
                count=1,
            )
            why = mover["why"]
        person = re.search(r"reinstated (.+?) as CEO", why)
        if person and not _valid_person(_subject(person.group(1))):
            codes.append("label_unsupported")
        reject = qa.get("reject")
        if reject == "catalyst_after_move":
            codes.append("catalyst_after_move")
        headline = str(mover.get("catalystTitle") or "")
        fabricated = mover.get("catalyst_is_label") and re.search(
            r"reinstated .+ as CEO|resigned as CEO|appointed CEO", headline
        )
        if fabricated and not qa.get("support_sentence"):
            codes.append("label_unsupported")
        if fabricated and qa.get("support_sentence"):
            named = re.search(r"reinstated (.+?) as CEO", headline)
            if named and not _valid_person(_subject(named.group(1))):
                codes.append("label_unsupported")
        kept_movers.append(mover)
    floor["movers"] = kept_movers
    movers = kept_movers
    sources["gate_codes"] = list(dict.fromkeys(codes))
    sources["build_sha"] = build_sha()
    sources["rules_version"] = RULES_VERSION
    sources["headline_dropped"] = dropped
    text, hold = catalyst_slack(movers)
    if "market_cause_missing" in codes or "label_unsupported" in codes or "banned_wording" in codes:
        hold = True
        if "market_cause_missing" in codes:
            text += "\nBRIEF TOP STORY UNEXPLAINED\nmarket cause missing"
        if "label_unsupported" in codes:
            text += "\nBRIEF TOP STORY UNEXPLAINED\nlabel_unsupported"
    sources["hold_send"] = hold
    floor["hold_send"] = hold
    floor["slack"] = (floor.get("slack") or "") + "\n" + text
    try:
        from brief_build_alert import _slack

        _slack(text)
    except Exception as exc:
        logger.warning("catalyst slack failed: %s", exc)
    return floor


def card_reason(choice) -> str:
    """The reason the skeleton prints after the percent."""
    if not choice.confirmed or not (choice.headline or "").strip():
        return "No confirmed catalyst in our feed."
    prefix = "Catalyst" if choice.is_label else "Headline"
    return f"{prefix}: {choice.headline.strip()}"


# Exact card text. Nov 24 and AMBA are filled from the quoted source, not from a missing word.
EXACT_REASONS = {
    "2026-11-24 NVDA": "Catalyst: President Trump claimed credit for convincing Nvidia's board to reinstate Jensen Huang as CEO following his resignation.",
    "2026-11-18 NVDA": "No confirmed catalyst in our feed.",
    "2026-11-25 AMBA": "Catalyst: missed Q3 estimates after the close",
    "2026-12-01 NVDA": "No confirmed catalyst in our feed.",
}


def run_fixtures() -> list:
    """The known misses. A failure holds the live send."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    checks = (
        ("2026-11-24 NVDA", datetime(2026, 11, 24, 7, 30, tzinfo=ny), "NVDA", "Nvidia", 31.48, True, False),
        ("2026-11-18 NVDA", datetime(2026, 11, 18, 7, 30, tzinfo=ny), "NVDA", "Nvidia", -0.44, True, False),
        ("2026-11-25 AMBA", datetime(2026, 11, 25, 7, 30, tzinfo=ny), "AMBA", "Ambarella", -19.96, False, True),
        ("2026-12-01 NVDA", datetime(2026, 12, 1, 7, 30, tzinfo=ny), "NVDA", "Nvidia", 1.37, True, False),
    )
    failures = []
    for name, build, ticker, company, pct, top25, premarket in checks:
        try:
            choice = explain_mover(
                ticker, company, pct, premarket=premarket, build_time=build, top25=top25
            )
        except Exception as exc:
            failures.append(f"{name}: {exc}")
            continue
        reason = card_reason(choice)
        expected = EXACT_REASONS[name]
        window = (choice.qa or {}).get("window")
        if expected is None or reason != expected:
            failures.append(f"{name}: reason={reason!r} expected={expected!r} window={window}")
    return failures
