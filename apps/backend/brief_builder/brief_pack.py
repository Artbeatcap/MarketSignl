"""Bars, quote timestamps, and headlines for the morning skeleton.

The skeleton does not fetch. This module does, and it fails open: a missing
quote timestamp simply means the tape stays on the prior close.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger("brief_pack")
NY = ZoneInfo("America/New_York")
INDEX = ("SPY", "QQQ", "IWM")
NAMES = {
    "NVDA": "Nvidia", "MSFT": "Microsoft", "AAPL": "Apple", "GOOGL": "Alphabet",
    "GOOG": "Alphabet", "AMZN": "Amazon", "META": "Meta", "AVGO": "Broadcom",
    "TSLA": "Tesla", "BRK.B": "Berkshire", "JPM": "JPMorgan", "LLY": "Lilly",
    "V": "Visa", "XOM": "Exxon", "UNH": "UnitedHealth", "MA": "Mastercard",
    "COST": "Costco", "WMT": "Walmart", "PG": "Procter", "JNJ": "Johnson",
    "HD": "Home Depot", "NFLX": "Netflix", "ORCL": "Oracle", "ABBV": "AbbVie",
    "BAC": "Bank of America", "CRM": "Salesforce", "BILL": "BILL",
}


def _prior_session(as_of: str) -> str:
    day = datetime.strptime(as_of, "%Y-%m-%d").date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day.isoformat()


def _company(ticker: str, movers: List[Dict[str, Any]]) -> str:
    for mover in movers:
        if str(mover.get("ticker") or "").upper() == ticker and mover.get("companyName"):
            return str(mover["companyName"])
    return NAMES.get(ticker, ticker)


def _bars_from_maps(tickers: List[str], session: str, today_map: Dict[str, Any], yest_map: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    previous = (datetime.strptime(session, "%Y-%m-%d").date() - timedelta(days=1))
    while previous.weekday() >= 5:
        previous -= timedelta(days=1)
    bars: Dict[str, List[Dict[str, Any]]] = {}
    for ticker in tickers:
        today = today_map.get(ticker) or {}
        yest = yest_map.get(ticker) or {}
        try:
            close = float(today.get("c"))
            prev = float(yest.get("c"))
        except (TypeError, ValueError):
            continue
        if close <= 0 or prev <= 0:
            continue
        bars[ticker] = [
            {"date": previous.isoformat(), "close": prev},
            {"date": session, "close": close},
        ]
    return bars


def _index_quotes() -> List[Dict[str, Any]]:
    from massive_client import _request, _snapshot_payload

    quotes = []
    for symbol in INDEX:
        try:
            snap = _snapshot_payload(_request(f"/v2/snapshot/locale/us/markets/stocks/tickers/{symbol}"))
        except Exception as exc:
            logger.warning("snapshot %s failed: %s", symbol, exc)
            continue
        minute = snap.get("min") if isinstance(snap.get("min"), dict) else {}
        day = snap.get("day") if isinstance(snap.get("day"), dict) else {}
        quoted = minute.get("t") or snap.get("updated")
        price = minute.get("c") or day.get("c")
        pct = snap.get("todaysChangePerc")
        quotes.append({"symbol": symbol, "pct": pct, "price": price, "quoted_at": quoted})
    return quotes


def _published_before(as_of: str) -> str:
    """Do not use a headline that was not out by 9:30 AM ET on asOf, or by the build clock if that is earlier."""
    from datetime import timezone

    import brief_clock

    now = brief_clock.now()
    morning = datetime.strptime(as_of, "%Y-%m-%d").replace(hour=9, minute=30, tzinfo=NY)
    cap = now if now < morning else morning
    return cap.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _headlines(tickers: List[str], companies: Dict[str, str], *, since: str, until: str) -> List[Dict[str, Any]]:
    from market_internals import PolygonError, _polygon_get

    def one(ticker: str) -> List[Dict[str, Any]]:
        try:
            data = _polygon_get(
                "/v2/reference/news",
                params={
                    "ticker": ticker,
                    "published_utc.gte": since,
                    "published_utc.lte": until,
                    "order": "desc",
                    "sort": "published_utc",
                    "limit": 12,
                },
            )
        except PolygonError as exc:
            logger.info("headline lookup failed for %s: %s", ticker, exc)
            return []
        rows = []
        for article in data.get("results") or []:
            title = str(article.get("title") or article.get("headline") or "").strip()
            if not title:
                continue
            published = str(article.get("published_utc") or "")
            if published and (published < since or published > until):
                continue
            rows.append({
                "ticker": ticker,
                "company": companies.get(ticker, ticker),
                "title": title,
                "tickers": [str(item).upper() for item in (article.get("tickers") or [])],
                "published_utc": published,
            })
        return rows

    found: List[Dict[str, Any]] = []
    pool = ThreadPoolExecutor(max_workers=6)
    try:
        futures = [pool.submit(one, ticker) for ticker in tickers]
        for future in as_completed(futures, timeout=45):
            try:
                found.extend(future.result(timeout=8))
            except Exception as exc:
                logger.info("headline future failed: %s", exc)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return found


def build_fact_pack(
    as_of: str,
    movers: Optional[List[Dict[str, Any]]] = None,
    *,
    session: Optional[str] = None,
    bar_maps: Optional[tuple] = None,
    live: bool = True,
) -> Dict[str, Any]:
    """Prior-session bars, index quote times, top-25 weights, and recent headlines.

    Index quotes are a live snapshot, so a replay (live=False) has none and the
    tape stays on the prior close.
    """
    movers = list(movers or [])
    session = session or _prior_session(as_of)
    weights: List[Dict[str, Any]] = []
    try:
        from index_weights import load_index_weights

        table = load_index_weights()
        weights = [
            {"ticker": ticker, "weight": weight}
            for ticker, weight in sorted(table.weights.items(), key=lambda item: -item[1])[:25]
        ]
    except Exception as exc:
        logger.warning("weights unavailable: %s", exc)

    tickers = list(dict.fromkeys(
        list(INDEX)
        + [str(mover.get("ticker") or "").upper() for mover in movers if mover.get("ticker")]
        + [row["ticker"] for row in weights]
        + ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLB", "XLRE", "XLU", "XLC"]
    ))
    bars: Dict[str, List[Dict[str, Any]]] = {}
    try:
        if bar_maps is None:
            from market_internals import get_session_bar_maps

            today_map, yest_map, _day = get_session_bar_maps(session)
        else:
            today_map, yest_map = bar_maps[0], bar_maps[1]
        bars = _bars_from_maps(tickers, session, today_map or {}, yest_map or {})
    except Exception as exc:
        logger.warning("daily bars unavailable: %s", exc)

    quotes = []
    if live:
        try:
            quotes = _index_quotes()
        except Exception as exc:
            logger.warning("index quotes unavailable: %s", exc)

    companies = {ticker: _company(ticker, movers) for ticker in tickers}
    news_tickers = list(dict.fromkeys(
        [row["ticker"] for row in weights]
        + [str(mover.get("ticker") or "").upper() for mover in movers if mover.get("ticker")]
    ))
    until = _published_before(as_of)
    since = f"{session}T02:30:00Z"
    try:
        articles = _headlines(news_tickers, companies, since=since, until=until)
    except Exception as exc:
        logger.warning("headlines unavailable: %s", exc)
        articles = []

    logger.info(
        "fact pack asOf=%s session=%s bars=%s quotes=%s articles=%s",
        as_of, session, len(bars), len(quotes), len(articles),
    )
    return {
        "as_of": as_of,
        "bars": bars,
        "quotes": quotes,
        "articles": articles,
        "weights": weights,
        "published_before": until,
    }
