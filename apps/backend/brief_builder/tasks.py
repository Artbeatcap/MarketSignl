"""
Task scheduler for automated daily market brief sending
"""
import schedule
import time
import logging
import os
from datetime import datetime, date
from pathlib import Path
import pytz
from market_brief_generator import send_market_brief_to_subscribers

logger = logging.getLogger(__name__)

# Track last send date (ET) to prevent duplicates in case of restarts
last_sent_date_et: date | None = None
eastern_tz = pytz.timezone("America/New_York")

# Send time, ET. The brief is built from a premarket snapshot, so this must
# stay before the 09:30 open.
# 07:30 ET so the ChartSignl artifact exists before the 07:50 missing-build
# check and at least 30 minutes before the 08:30 send. The send time itself
# stays 08:30.
SEND_HOUR_ET = 7
SEND_MINUTE_ET = 30

# Two systemd units run this scheduler (newsletter-scheduler and
# market-brief-scheduler), each with its own in-memory flag, and the catch-up
# gate below fires on any start after the cutoff. That combination sent the
# brief twice on 2026-08-26 — once on schedule and again when a deploy
# restarted a scheduler at midday. The claim therefore has to be a single
# atomic operation visible to every process, not a per-process variable.
_STATE_DIR = Path(__file__).resolve().parent / ".brief_state"
_MARKER_RETENTION_DAYS = 7


def _marker_for(day: date) -> Path:
    return _STATE_DIR / f"daily-{day.isoformat()}"


def _claim_day(day: date) -> bool:
    """
    Exclusive-create the day's marker. Exactly one caller can win, so two
    schedulers polling the same minute cannot both send.
    """
    try:
        _STATE_DIR.mkdir(exist_ok=True)
        fd = os.open(_marker_for(day), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    except OSError as exc:
        # Fail closed: a duplicate blast to every subscriber is worse than a
        # missed send, and a missed send is loud enough to notice.
        logger.error("could not claim daily-brief send for %s: %s", day, exc)
        return False

    try:
        os.write(fd, datetime.now(eastern_tz).isoformat().encode())
    finally:
        os.close(fd)
    return True


def _release_day(day: date) -> None:
    """Drop the claim so a later retry can still deliver today's brief."""
    try:
        _marker_for(day).unlink(missing_ok=True)
    except OSError as exc:
        logger.error("could not release daily-brief claim for %s: %s", day, exc)


def _prune_markers(today: date) -> None:
    try:
        for marker in _STATE_DIR.glob("daily-*"):
            try:
                stamp = date.fromisoformat(marker.name.removeprefix("daily-"))
            except ValueError:
                continue
            if (today - stamp).days > _MARKER_RETENTION_DAYS:
                marker.unlink(missing_ok=True)
    except OSError:
        pass


def _already_sent(today_et: date) -> bool:
    return _marker_for(today_et).exists()


def send_daily_brief():
    """Send the daily market brief to all confirmed subscribers once per day (ET)."""
    global last_sent_date_et
    today_et = datetime.now(eastern_tz).date()

    if not _claim_day(today_et):
        logger.info("Daily brief already claimed for today (ET). Skipping duplicate send.")
        return 0

    try:
        logger.info(
            "Starting scheduled daily brief sending (%02d:%02d ET)",
            SEND_HOUR_ET,
            SEND_MINUTE_ET,
        )
        success_count = send_market_brief_to_subscribers()
        last_sent_date_et = today_et
        _prune_markers(today_et)
        logger.info(f"Daily brief sent to {success_count} subscribers")
        return success_count
    except Exception as e:
        _release_day(today_et)
        logger.error(f"Error in scheduled daily brief: {str(e)}")
        try:
            from brief_build_alert import alert_build_failed

            alert_build_failed(today_et.isoformat(), str(e))
        except Exception:
            logger.exception("morning brief failure alert did not send")
        return 0


def check_and_send_daily():
    """Send at or after 08:15 ET on weekdays, once per day (prevents misses)."""
    now_et = datetime.now(eastern_tz)

    # Only Monday (0) through Friday (4)
    if now_et.weekday() > 4:
        return

    if _already_sent(now_et.date()):
        return

    cutoff = SEND_HOUR_ET * 60 + SEND_MINUTE_ET
    if now_et.hour * 60 + now_et.minute >= cutoff:
        send_daily_brief()


def check_catalyst_retry():
    """One rebuild at 8:10 ET when the 7:30 build held an unexplained top mover."""
    now_et = datetime.now(eastern_tz)
    if now_et.weekday() > 4:
        return
    if now_et.hour * 60 + now_et.minute < 8 * 60 + 10:
        return
    hold = _STATE_DIR / f"hold-{now_et.date().isoformat()}"
    done = _STATE_DIR / f"retried-{now_et.date().isoformat()}"
    if not hold.exists() or done.exists():
        return
    done.write_text(now_et.isoformat(), encoding="utf-8")
    logger.info("8:10 catalyst retry for %s", now_et.date())
    try:
        from market_brief_generator import send_market_brief_to_subscribers
        send_market_brief_to_subscribers()
    except Exception as exc:
        logger.error("catalyst retry failed: %s", exc)


def setup_schedule():
    """Minute-level scheduler; the ET cutoff is enforced inside the task."""
    schedule.every().minute.do(check_and_send_daily)
    schedule.every().minute.do(check_catalyst_retry)
    logger.info(
        "Daily brief checks every minute; sends once after %02d:%02d AM ET Mon-Fri",
        SEND_HOUR_ET,
        SEND_MINUTE_ET,
    )


def run_scheduler():
    """Run the scheduler continuously"""
    setup_schedule()
    while True:
        schedule.run_pending()
        time.sleep(60)  # Check every minute


def _send_url() -> str:
    ingest = os.getenv("CHARTSIGNL_DAILY_INGEST_URL", "").strip() or "https://api.chartsignl.com/api/internal/daily-brief/ingest"
    return ingest.rsplit("/", 1)[0] + "/send"


def rehearse(as_of: str, clock: str | None, test_email: str | None, *, record: bool = False) -> int:
    """Build asOf at clock and send it through the real send route to one address.

    Nothing is ingested, published, or written to brief_runs; the route takes
    the artifact inline and evaluates freshness at the given clock.
    """
    import json

    import requests

    import brief_clock
    from daily_content_publisher import build_ingest_artifact

    brief_clock.set_clock(as_of, clock, test=True)
    if record:
        os.environ["BRIEF_RECORD_FIXTURE"] = "1"
    from daily_brief_v2 import build_daily_brief

    context = build_daily_brief()
    artifact = build_ingest_artifact(context)
    summary = {
        "asOf": as_of,
        "clock": brief_clock.now().isoformat(),
        "data_stale": context.get("data_stale"),
        "hold_send": context.get("hold_send"),
        "preheader": context.get("preheader"),
        "opening": (context.get("sections") or {}).get("opening_bias"),
        "cards": [f"{m.get('ticker')} {m.get('pct')}: {m.get('why')}" for m in context.get("movers") or []],
        "headlines": [h.get("headline") for h in (context.get("headlines") or [])[:3]],
        "slack_line": context.get("slack_line"),
        "gates": (context.get("brief_sources") or {}).get("gates"),
        "lead_story": ((context.get("brief_sources") or {}).get("lead_story") or {}).get("sentence"),
    }
    print(json.dumps({"event": "rehearsal_build", **summary}, indent=1, default=str))
    if not test_email:
        return 0 if not context.get("hold_send") else 2
    if context.get("hold_send"):
        print(json.dumps({"event": "rehearsal_held", "asOf": as_of}))
        return 2
    secret = (os.getenv("CHARTSIGNL_CRON_SECRET") or os.getenv("CRON_SECRET") or "").strip()
    if not secret:
        raise SystemExit("CHARTSIGNL_CRON_SECRET is not set; cannot call the send route")
    resp = requests.post(
        _send_url(),
        params={"testEmail": test_email},
        json={"artifact": artifact, "clock": brief_clock.now().isoformat()},
        headers={"x-cron-secret": secret},
        timeout=300,
    )
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text[:500]}
    content = body.pop("content", None) or {}
    print(json.dumps({
        "event": "rehearsal_send",
        "http_status": resp.status_code,
        **{k: v for k, v in body.items() if k != "content"},
        "sent_opening": (content.get("sections") or {}).get("opening_bias"),
        "sent_cards": [f"{m.get('ticker')} {m.get('pct')}: {m.get('why')}" for m in content.get("movers") or []],
        "sent_headlines": [h.get("headline") for h in (content.get("headlines") or [])[:3]],
    }, indent=1, default=str))
    return 0 if resp.ok and body.get("success") else 1


def _cli(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Morning brief scheduler. With --asOf, one test build instead.")
    parser.add_argument("--asOf", dest="as_of", help="brief date, YYYY-MM-DD (replay or rehearsal)")
    parser.add_argument("--clock", help='build time, e.g. "2026-12-07T07:30:00-05:00" (default 07:30 ET on asOf)')
    parser.add_argument("--send-test", dest="send_test", help="send the result through the real route to this address only")
    parser.add_argument("--preflight", action="store_true", help="run BRIEF PREFLIGHT and exit")
    parser.add_argument("--record-fixture", action="store_true", help="record fixtures/brief/<asOf>.json while building")
    parser.add_argument("--freeze-fixture", action="store_true", help="write the fixture's current offline output as expected text")
    args = parser.parse_args(argv)
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    if args.preflight:
        from brief_preflight import run_preflight

        failures = run_preflight(args.as_of or datetime.now(eastern_tz).date().isoformat())
        for line in failures:
            print(line)
        print("BRIEF PREFLIGHT", "fail" if failures else "pass")
        return 1 if failures else 0
    if args.freeze_fixture:
        import json

        from brief_preflight import freeze_expected

        print(json.dumps(freeze_expected(args.as_of), indent=1))
        return 0
    if args.as_of:
        return rehearse(args.as_of, args.clock, args.send_test, record=args.record_fixture)
    logger.info("Starting market brief scheduler...")
    run_scheduler()
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())