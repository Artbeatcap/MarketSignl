"""The dominant story of the prior session, found on every build.

Separate from the |SPY| >= 2% market-cause pass. Articles about the session's
movers, drivers, asset ETFs and sector ETFs are clustered by shared keywords.
A cluster explains a ticker when one of its articles is tagged with it (or,
for an asset ETF, names the asset). Score = distinct supporting articles x
combined dollar volume of the explained tickers that moved 3% or more.

The top cluster is the lead story when it explains two tickers that each moved
5% or more on $250M or more traded, or one that moved 5% or more on $5B.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger("lead_story")

ASSET_ETFS: Dict[str, Tuple[str, ...]] = {
    "IBIT": ("bitcoin",),
    "ETHA": ("ether", "ethereum"),
    "GLD": ("gold",),
    "USO": ("oil", "crude", "opec"),
    "TLT": ("treasury", "treasuries", "bond yields"),
    "UUP": ("dollar",),
}
SECTOR_ETFS = ("XLK", "XLF", "XLV", "XLY", "XLP", "XLE", "XLI", "XLB", "XLRE", "XLU", "XLC")
SEED_MIN_PCT = 3.0
EXPLAIN_MIN_PCT = 3.0
QUALIFY_PCT = 5.0
QUALIFY_DV = 250e6
QUALIFY_SINGLE_DV = 5e9
NAMED_MAX = 3
# A mover folds into the lead-story card only on this much evidence, or when the sentence names it.
GROUP_EVIDENCE = 4
# At least this share of a ticker's window coverage must be this event before it is named or grouped.
MIN_SHARE = 0.3
# Extra seeds: tickers that moved this much on this much traded, largest dollar volume first.
EXTRA_SEED_PCT = 5.0
EXTRA_SEED_DV = 250e6
EXTRA_SEED_MAX = 15

# Keywords that link unrelated stories.
GENERIC_TERMS = {
    "stock market", "stocks", "stock", "investing", "investors", "ai", "ai stocks", "artificial intelligence",
    "growth stocks", "valuation", "earnings", "s&p 500", "nasdaq", "nasdaq composite", "dow jones",
    "dow jones industrial average", "etf", "etfs", "wall street", "market", "markets", "tech stocks",
    "technology stocks", "zacks rank", "dividend", "dividends", "buy", "sell", "hold", "analyst", "analysts",
    "price target", "stock performance", "market volatility", "volatility", "trading", "options",
    "call options", "put options", "high-risk stocks", "long-term investing", "retirement", "portfolio",
    "december stock performance", "november sell-off", "2027 investing", "year-end", "stock market today",
    "sell-off", "rally", "cryptocurrency", "cryptocurrency market", "crypto", "big data", "cloud computing",
    "guidance", "bear market", "bull market", "index inclusion", "nasdaq-100", "semiconductors",
}
_FINANCE_TERM = re.compile(
    r"\b(p/e|eps|estimate|estimates|revisions?|margin|margins|cash flow|outlook|capex|capital expenditures?|"
    r"revenue|revenues|profit|valuation|multiple|dividend|buyback|share repurchase|fiscal|quarter|q[1-4]|"
    r"zacks|rank|growth|returns?|yield)\b",
    re.I,
)

EVERGREEN = re.compile(
    r"Warren Buffett|Recommends|\b\d+\s+Steps\b|\bSteps to\b|Pieces of Advice|Best Buy Before|Should You|"
    r"Is It Time|Millionaire|Better Buy|Time to Buy|Is It a Buy|Too Late to Buy|^\s*\d+\s+.*Stocks\b|"
    r"Here's Why|I'd Buy|I Would Buy|Where Will|Analyst Blog|Highlights|Stock a Buy|a Buy Now|"
    r"What You Have to Believe",
    re.I,
)
_TITLE_DATE_PREFIX = re.compile(
    r"^(?:Stock|Crypto|Bitcoin)?\s*Market Today,\s+[A-Z][a-z]{2,8}\.?\s+\d{1,2}:\s*", re.I
)
_TITLE_TAIL = re.compile(
    r"[.?!]\s+(?:Here's|Here Is|What|Why|How|Is|Should)\b.*$|\s*\((?:And\s+)?(?:What|Here's|Why|How|Hint)\b[^)]*\)\s*$",
    re.I,
)


def is_evergreen(title: str) -> bool:
    return bool(EVERGREEN.search(title or ""))


def clean_title(title: str) -> str:
    text = _TITLE_DATE_PREFIX.sub("", (title or "").strip())
    text = _TITLE_TAIL.sub("", text)
    return text.strip().rstrip(".")


def _terms(article: Any) -> Set[str]:
    out = set()
    for raw in getattr(article, "keywords", None) or []:
        term = str(raw).strip().lower()
        if term and term not in GENERIC_TERMS and len(term) > 2 and not _FINANCE_TERM.search(term):
            out.add(term)
    return out


def session_moves(today_map: Dict[str, Any], yest_map: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    """Close-to-close percent and dollar volume for every ticker with both bars."""
    moves: Dict[str, Dict[str, float]] = {}
    for ticker, bar in (today_map or {}).items():
        prev = (yest_map or {}).get(ticker)
        try:
            close = float(bar["c"])
            prev_close = float(prev["c"])
            volume = float(bar.get("v") or 0)
        except (TypeError, KeyError, ValueError):
            continue
        if close <= 0 or prev_close <= 0:
            continue
        price = float(bar.get("vw") or close)
        moves[ticker] = {"pct": (close / prev_close - 1.0) * 100.0, "dv": price * volume, "close": close}
    return moves


def event_terms(window_terms: List[Set[str]], baseline_terms: List[Set[str]]) -> Set[str]:
    """Keywords in three or more window articles whose burst is twice the prior five sessions' count.

    catalyst_cluster._is_background's test, made stricter because one window
    is compared with five sessions: a theme covered every day (a company name,
    "AI infrastructure") is background, not the event.
    """
    window = Counter(term for terms in window_terms for term in terms)
    baseline = Counter(term for terms in baseline_terms for term in terms)
    return {term for term, count in window.items() if count >= 3 and count >= 2 * baseline.get(term, 0)}


MERGE_OVERLAP = 0.5


def _components(articles: Sequence[Any], terms: List[Set[str]]) -> List[List[int]]:
    """One event per group of event terms that co-occur.

    Two terms merge when at least half the articles carrying the rarer one
    also carry the other. Linking articles directly chains unrelated events
    through one roundup that mentions both.
    """
    carriers: Dict[str, Set[int]] = {}
    for index, found in enumerate(terms):
        for term in found:
            carriers.setdefault(term, set()).add(index)
    names = sorted(carriers)
    parent = {name: name for name in names}

    def root(name: str) -> str:
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    for i, left in enumerate(names):
        for right in names[i + 1:]:
            a, b = carriers[left], carriers[right]
            if len(a & b) / min(len(a), len(b)) >= MERGE_OVERLAP:
                parent[root(left)] = root(right)
    groups: Dict[str, Set[int]] = {}
    for name in names:
        groups.setdefault(root(name), set()).update(carriers[name])
    return [sorted(group) for group in groups.values()]


def _names_ticker(title: str, ticker: str, company: str) -> bool:
    if re.search(rf"(?<![A-Za-z$]){re.escape(ticker)}(?![A-Za-z])", title or ""):
        return True
    base = re.sub(r"[^A-Za-z0-9 ]", " ", company or "").split()
    word = base[0] if base else ""
    return len(word) >= 4 and bool(re.search(rf"\b{re.escape(word)}\b", title or "", re.I))


def _explained(
    members: Sequence[Any],
    member_terms: Sequence[Set[str]],
    moves: Dict[str, Dict[str, float]],
    eligible: Callable[[str], bool],
    company_of: Callable[[str], str],
) -> Dict[str, Dict[str, float]]:
    """Tagged by two articles in the event, or named by a title, or an article's primary ticker.

    Polygon tags are loose; one tag alone does not tie a ticker to the event.
    Each row carries `evidence`: reporting articles that tag it, plus titles
    that name it (for an asset ETF, titles that name the asset).
    """
    tags: Counter = Counter()
    evidence: Counter = Counter()
    moved: Counter = Counter()
    strong: Set[str] = set()
    for article in members:
        title = str(getattr(article, "title", "") or "")
        reporting = not is_evergreen(title) and not title.rstrip().endswith("?")
        tickers = [str(t).upper() for t in (getattr(article, "tickers", None) or [])]
        for index, ticker in enumerate(dict.fromkeys(tickers)):
            tags[ticker] += 1
            named = _names_ticker(title, ticker, company_of(ticker))
            if index == 0 or named:
                strong.add(ticker)
            evidence[ticker] += int(reporting) + int(named)
            if named and reporting and _REPORTS_MOVE.search(title):
                moved[ticker] += 1
    logger.debug("tags %s strong %s", dict(tags.most_common(15)), sorted(strong)[:20])
    out: Dict[str, Dict[str, float]] = {}
    for ticker, count in tags.items():
        if count < 2 and ticker not in strong:
            continue
        move = moves.get(ticker)
        if move and abs(move["pct"]) >= EXPLAIN_MIN_PCT and eligible(ticker):
            out[ticker] = {**move, "evidence": evidence[ticker], "tags": count, "moved": moved[ticker]}
    words = set().union(*member_terms) if member_terms else set()
    titles = [str(getattr(a, "title", "")).lower() for a in members]
    blob = " ".join(words) + " " + " ".join(titles)
    for etf, assets in ASSET_ETFS.items():
        move = moves.get(etf)
        if not move or abs(move["pct"]) < EXPLAIN_MIN_PCT:
            continue
        if any(re.search(rf"\b{re.escape(a)}\b", blob) for a in assets):
            named = sum(1 for t in titles if any(re.search(rf"\b{re.escape(a)}\b", t) for a in assets))
            out[etf] = {**move, "evidence": max(evidence[etf], named), "share": 1.0}
    return out


def _attach_share(explained: Dict[str, Dict[str, float]], tag_totals: Counter) -> None:
    """Share of a ticker's window coverage that belongs to this event.

    Dec 3: Anthropic co-signed the warning and is tagged on its articles, but
    most of its own coverage that day was Nasdaq-100 inclusion, which is what
    moved it. A ticker whose coverage is mostly another story is not named.
    """
    for ticker, row in explained.items():
        if "share" in row:
            continue
        total = tag_totals.get(ticker, 0)
        row["share"] = (row.get("tags", 0) / total) if total else 0.0


def _qualifies(explained: Dict[str, Dict[str, float]]) -> bool:
    big = [m for m in explained.values() if abs(m["pct"]) >= QUALIFY_PCT and m["dv"] >= QUALIFY_DV]
    if len(big) >= 2:
        return True
    return any(abs(m["pct"]) >= QUALIFY_PCT and m["dv"] >= QUALIFY_SINGLE_DV for m in explained.values())


def _named(explained: Dict[str, Dict[str, float]]) -> List[str]:
    """The best-evidenced ticker each way (dollar volume breaks ties), then the largest move.

    Only tickers whose coverage is mostly this event (share) can be named.
    """
    owned = {t: m for t, m in explained.items() if m.get("share", 1.0) >= MIN_SHARE}
    big = {t: m for t, m in owned.items() if abs(m["pct"]) >= QUALIFY_PCT and m["dv"] >= QUALIFY_DV}
    if not big:
        big = {t: m for t, m in owned.items() if abs(m["pct"]) >= QUALIFY_PCT}
    picks: List[str] = []
    for sign in (1, -1):
        side = [t for t, m in big.items() if (m["pct"] > 0) == (sign > 0)]
        if side:
            picks.append(max(side, key=lambda t: (big[t].get("evidence", 0), big[t]["dv"])))
    picks.sort(key=lambda t: -big[t]["dv"])
    biggest = max(big, key=lambda t: abs(big[t]["pct"]), default=None)
    if biggest and biggest not in picks:
        picks.append(biggest)
    return picks[:NAMED_MAX]


_REPORTS_MOVE = re.compile(
    r"\b(crash\w*|plung\w*|tumbl\w*|sink\w*|sank|slid\w*|fall\w*|fell|drop\w*|sell-off|sells? off|sold off|"
    r"clobber\w*|hammer\w*|pummel\w*|slump\w*|tank\w*|plummet\w*|rout|"
    r"surg\w*|soar\w*|jump\w*|rall\w*|spik\w*|climb\w*)\b",
    re.I,
)


def _lead_article(members: Sequence[Any], core: List[str], named: List[str], cutoff_utc: str) -> Optional[Any]:
    asset_words = [w for t in named for w in ASSET_ETFS.get(t, ())]
    best = None
    for article in members:
        title = str(getattr(article, "title", "") or "")
        published = str(getattr(article, "published_utc", "") or "")
        if not title or is_evergreen(title) or title.rstrip().endswith("?") or (cutoff_utc and published > cutoff_utc):
            continue
        lower = title.lower()
        hits = sum(1 for term in core if term in lower)
        hits += sum(1 for word in asset_words if re.search(rf"\b{word}\b", lower))
        hits += sum(1 for ticker in named if re.search(rf"(?<![A-Za-z]){ticker}(?![A-Za-z])", title))
        reports = 1 if _REPORTS_MOVE.search(title) else 0
        single = 0 if re.search(r"[.!?]\s+[A-Z]", clean_title(title)) else 1
        key = (single, reports, hits, -_epoch(published))
        if best is None or key > best[0]:
            best = (key, article)
    return best[1] if best else None


def _epoch(published: str) -> float:
    try:
        return datetime.fromisoformat(published.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _ticker_bits(named: List[str], moves: Dict[str, Dict[str, float]]) -> str:
    bits = []
    for ticker in named:
        pct = moves[ticker]["pct"]
        bits.append(f"${ticker} {'rose' if pct > 0 else 'fell'} {abs(pct):.2f}%")
    if len(bits) <= 1:
        return "".join(bits)
    return ", ".join(bits[:-1]) + " and " + bits[-1]


def find_lead_story(
    *,
    session: str,
    window_start_utc: datetime,
    cutoff_utc: datetime,
    baseline_start_utc: datetime,
    weekday: str,
    moves: Dict[str, Dict[str, float]],
    seed_tickers: Iterable[str],
    fetch: Callable[[Optional[str], datetime, datetime], Tuple[List[Any], Dict[str, Any]]],
    eligible: Callable[[str], bool],
    company_of: Callable[[str], str] = lambda _ticker: "",
) -> Dict[str, Any]:
    """Returns {"lead": {...} or None, "clusters": [...]} for logs and the brief."""
    big_movers = sorted(
        (t for t, m in moves.items() if abs(m["pct"]) >= EXTRA_SEED_PCT and m["dv"] >= EXTRA_SEED_DV),
        key=lambda t: -moves[t]["dv"],
    )
    extra: List[str] = []
    for ticker in big_movers:
        if len(extra) >= EXTRA_SEED_MAX:
            break
        if eligible(ticker):
            extra.append(ticker)
    seeds = []
    for ticker in list(dict.fromkeys([str(t).upper() for t in seed_tickers] + list(ASSET_ETFS) + list(SECTOR_ETFS) + extra)):
        move = moves.get(ticker)
        if move and abs(move["pct"]) >= SEED_MIN_PCT:
            seeds.append(ticker)
    pool: Dict[str, Any] = {}
    background: Dict[str, Any] = {}
    for ticker in seeds:
        for start, end, bucket in ((window_start_utc, cutoff_utc, pool), (baseline_start_utc, window_start_utc, background)):
            try:
                rows, _meta = fetch(ticker, start, end)
            except Exception as exc:
                logger.info("lead story fetch failed for %s: %s", ticker, exc)
                continue
            for article in rows:
                key = getattr(article, "url", "") or getattr(article, "title", "")
                bucket.setdefault(key, article)
    articles = list(pool.values())
    events = event_terms([_terms(a) for a in articles], [_terms(a) for a in background.values()])
    if logger.isEnabledFor(logging.DEBUG):
        window_n = Counter(t for a in articles for t in _terms(a))
        base_n = Counter(t for a in background.values() for t in _terms(a))
        logger.debug("event terms %s", sorted(((window_n[t], base_n.get(t, 0), t) for t in events), reverse=True)[:40])
    terms = [_terms(article) & events for article in articles]
    cutoff_text = cutoff_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tag_totals: Counter = Counter(
        str(t).upper() for a in articles for t in dict.fromkeys(getattr(a, "tickers", None) or [])
    )
    clusters = []
    for group in _components(articles, terms):
        members = [articles[i] for i in group]
        member_terms = [terms[i] for i in group]
        supporting = [a for a in members if not is_evergreen(getattr(a, "title", ""))]
        explained = _explained(members, member_terms, moves, eligible, company_of)
        _attach_share(explained, tag_totals)
        if len(supporting) < 2 or not explained:
            continue
        counted = sum(m["dv"] for m in explained.values() if abs(m["pct"]) >= EXPLAIN_MIN_PCT)
        core = [term for term, _n in Counter(t for ts in member_terms for t in ts).most_common(6)]
        clusters.append({
            "score": len(supporting) * counted,
            "articles": len(supporting),
            "dollar_volume": counted,
            "explained": explained,
            "core": core,
            "members": members,
            "qualifies": _qualifies(explained),
        })
    clusters.sort(key=lambda c: -c["score"])
    summary = [
        {
            "score": round(c["score"] / 1e9, 1),
            "articles": c["articles"],
            "tickers": sorted(c["explained"], key=lambda t: -c["explained"][t]["dv"])[:8],
            "core": c["core"][:4],
            "qualifies": c["qualifies"],
        }
        for c in clusters[:5]
    ]
    if not clusters or not clusters[0]["qualifies"]:
        return {"lead": None, "clusters": summary}
    top = clusters[0]
    named = _named(top["explained"])
    article = _lead_article(top["members"], top["core"], named, cutoff_text)
    if article is None:
        return {"lead": None, "clusters": summary}
    headline = clean_title(article.title)
    tickers_text = _ticker_bits(named, moves)
    sentence = f"Lead story {weekday}: {headline}; {tickers_text}."
    group = sorted(
        (
            t for t, m in top["explained"].items()
            if abs(m["pct"]) >= QUALIFY_PCT
            and (
                t in named
                or m.get("moved", 0) >= 1
                or (m.get("evidence", 0) >= GROUP_EVIDENCE and m.get("share", 1.0) >= MIN_SHARE)
            )
        ),
        key=lambda t: -top["explained"][t]["dv"],
    )
    lead = {
        "session": session,
        "headline": headline,
        "article_title": article.title,
        "url": getattr(article, "url", None),
        "published_utc": getattr(article, "published_utc", ""),
        "summary": (getattr(article, "description", "") or "")[:240],
        "named": named,
        "moves": {t: round(moves[t]["pct"], 2) for t in set(named) | set(group)},
        "dollar_volume": {t: round(moves[t]["dv"]) for t in set(named) | set(group)},
        "group": group,
        "core": top["core"][:4],
        "sentence": sentence,
        "tickers_text": tickers_text,
        "articles": top["articles"],
        "score": top["score"],
        "related": _related(top["members"], article, top["core"], cutoff_text),
    }
    return {"lead": lead, "clusters": summary}


def _related(members: Sequence[Any], lead_article: Any, core: List[str], cutoff_utc: str, limit: int = 2) -> List[Dict[str, str]]:
    """Other reporting articles on the lead story, for the Headlines after the lead article."""
    seen = {clean_title(lead_article.title).lower()}
    rows = []
    for article in members:
        title = str(getattr(article, "title", "") or "")
        published = str(getattr(article, "published_utc", "") or "")
        if not title or not getattr(article, "url", "") or is_evergreen(title) or title.rstrip().endswith("?"):
            continue
        if cutoff_utc and published > cutoff_utc:
            continue
        key = clean_title(title).lower()
        if key in seen:
            continue
        seen.add(key)
        hits = sum(1 for term in core if term in title.lower())
        rows.append(((1 if _REPORTS_MOVE.search(title) else 0, hits, -_epoch(published)), article))
    rows.sort(key=lambda row: row[0], reverse=True)
    return [
        {"headline": a.title, "url": a.url, "summary": (getattr(a, "description", "") or "")[:240]}
        for _key, a in rows[:limit]
    ]


def group_label(lead: Dict[str, Any]) -> str:
    words = []
    for term in lead.get("core") or []:
        pretty = term.upper() if len(term) <= 4 else term.title()
        if pretty not in words:
            words.append(pretty)
    return ", ".join(words[:3])


def group_card(lead: Dict[str, Any], movers: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Fold movers that share the lead story into one card. Unchanged when none share it."""
    shared = {t for t in lead.get("group") or []}
    folded = [m for m in movers if str(m.get("ticker") or "").upper() in shared and m.get("window") != "premarket"]
    if not folded:
        return movers, None
    named = list(lead.get("named") or [])
    tickers = list(dict.fromkeys(named + [str(m["ticker"]).upper() for m in folded]))
    moves = lead.get("moves") or {}
    first = tickers[0]
    pct = float(moves.get(first, 0.0))
    bits = [f"${t} {'rose' if moves[t] > 0 else 'fell'} {abs(moves[t]):.2f}%" for t in tickers if t in moves]
    why = f"{lead['headline']}. " + (", ".join(bits[:-1]) + " and " + bits[-1] if len(bits) > 1 else bits[0]) + "."
    card = {
        "ticker": first,
        "pct": f"{pct:+.2f}%",
        "dir": "down" if pct < 0 else "up",
        "why": why,
        "companyName": f"Lead story: {group_label(lead)}",
        "reasonUrl": lead.get("url"),
        "window": "prior_session",
        "hasCatalyst": True,
        "groupTickers": tickers,
        "lead_story": True,
    }
    kept = [m for m in movers if m not in folded]
    return [card] + kept, card
