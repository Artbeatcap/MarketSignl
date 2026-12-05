#!/usr/bin/env python3
"""
POST daily brief context to ChartSignl ingest (cross-app contract).

Env:
  CHARTSIGNL_DAILY_INGEST_URL   e.g. https://api.chartsignl.com/api/internal/daily-brief/ingest
  WEEKLY_CONTENT_INGEST_SECRET  shared secret (sent as x-ingest-secret header)
    Optional override: DAILY_CONTENT_INGEST_SECRET

Non-fatal: callers should not abort the OP daily job on publish failure.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger("daily_content_publisher")

CONTRACT_KEYS = (
    "sections",
    "tape",
    "sectors",
    "movers",
    "levels",
    "catalyst_bullets",
    "headlines",
    "scenarios",
)

METADATA_KEYS = (
    "date_label",
    "preheader",
    "generated_at",
    "data_stale",
)

DEFAULT_INGEST_URL = "https://api.chartsignl.com/api/internal/daily-brief/ingest"
POST_TIMEOUT_SEC = 30


def _omit_nulls(value: Any) -> Any:
    """JSON null fails ChartSignl optional string fields; drop nulls instead."""
    if isinstance(value, dict):
        return {k: _omit_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_omit_nulls(v) for v in value]
    return value


def build_ingest_artifact(ctx: dict) -> dict:
    """Extract neutral ChartSignl contract keys from full OP daily context."""
    artifact: Dict[str, Any] = {"schema_version": 1}
    for key in CONTRACT_KEYS:
        if key in ctx:
            artifact[key] = ctx[key]
    for key in METADATA_KEYS:
        if key in ctx:
            artifact[key] = ctx[key]
    if "data_stale" not in artifact:
        artifact["data_stale"] = False
    for key in ("assembly", "section_outcomes", "brief_sources", "slack_line"):
        if key in ctx:
            artifact[key] = ctx[key]
    tape = artifact.get("tape")
    if isinstance(tape, list):
        kept = []
        for row in tape:
            pct = row.get("pct") if isinstance(row, dict) else None
            if isinstance(pct, bool) or not isinstance(pct, (int, float)):
                symbol = row.get("symbol") if isinstance(row, dict) else "?"
                logger.warning("dropping tape row without a percent: %s", symbol)
                continue
            kept.append(row)
        artifact["tape"] = kept
    return _omit_nulls(artifact)


def summarize_contract_keys(ctx: dict) -> str:
    """One-line summary for dry-run logging."""
    parts = []
    for key in CONTRACT_KEYS:
        val = ctx.get(key)
        if key == "sections" and isinstance(val, dict):
            parts.append(f"sections={len(val)} fields")
        elif isinstance(val, list):
            parts.append(f"{key}={len(val)}")
        elif isinstance(val, dict):
            parts.append(f"{key}={len(val)} keys")
        elif val:
            parts.append(f"{key}=ok")
        else:
            parts.append(f"{key}=empty")
    return ", ".join(parts)


def _ingest_config() -> tuple[Optional[str], Optional[str]]:
    url = (os.getenv("CHARTSIGNL_DAILY_INGEST_URL") or DEFAULT_INGEST_URL).strip()
    secret = (
        os.getenv("DAILY_CONTENT_INGEST_SECRET")
        or os.getenv("WEEKLY_CONTENT_INGEST_SECRET")
        or ""
    ).strip()
    if not secret:
        return None, None
    return url, secret


def publish_daily_content(ctx: dict) -> bool:
    """
    POST ingest artifact to ChartSignl. Returns True on 2xx, False otherwise.
    Never raises — OP daily send must not depend on ChartSignl availability.
    """
    url, secret = _ingest_config()
    if not url or not secret:
        logger.warning(
            "ChartSignl daily ingest skipped (set CHARTSIGNL_DAILY_INGEST_URL and "
            "WEEKLY_CONTENT_INGEST_SECRET or DAILY_CONTENT_INGEST_SECRET to enable)"
        )
        return False

    artifact = build_ingest_artifact(ctx)
    try:
        resp = requests.post(
            url,
            json=artifact,
            headers={
                "x-ingest-secret": secret,
                "Content-Type": "application/json",
            },
            timeout=POST_TIMEOUT_SEC,
        )
        if resp.status_code >= 400:
            detail = (resp.text or "")[:500]
            logger.warning(
                "ChartSignl daily ingest failed: HTTP %s — %s",
                resp.status_code,
                detail,
            )
            try:
                from brief_build_alert import alert_build_failed

                alert_build_failed(
                    str(artifact.get("date_label") or ""),
                    f"ChartSignl ingest HTTP {resp.status_code}: {detail}",
                )
            except Exception:
                logger.exception("morning brief failure alert did not send")
            return False
        logger.info("ChartSignl daily ingest succeeded (HTTP %s)", resp.status_code)
        return True
    except Exception as exc:
        logger.warning("ChartSignl daily ingest failed (non-fatal): %s", exc)
        return False
