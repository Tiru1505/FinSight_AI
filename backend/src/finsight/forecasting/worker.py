"""Background worker for forecast jobs, using PostgreSQL as the queue.

    finsight-worker            # poll forever
    finsight-worker --once     # process at most one job and exit (tests, cron)

Jobs are claimed with SELECT ... FOR UPDATE SKIP LOCKED, so several workers can run
safely. Training happens here, never in the API process. On startup, jobs left
'running' by a crashed worker are marked failed so they're not silently stuck.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from finsight.db.models import ForecastJob
from finsight.forecasting.cli import run_forecasts

log = logging.getLogger("finsight.worker")
STALE_AFTER = timedelta(hours=2)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def fail_stale_jobs(factory: sessionmaker) -> int:
    with factory.begin() as s:
        res = s.execute(update(ForecastJob)
                        .where(ForecastJob.status == "running", ForecastJob.started_at < _now() - STALE_AFTER)
                        .values(status="failed", finished_at=_now(),
                                error="worker stopped while the job was running; resubmit it"))
        return res.rowcount or 0


def claim_next(factory: sessionmaker) -> ForecastJob | None:
    with factory.begin() as s:
        job = s.scalar(select(ForecastJob).where(ForecastJob.status == "queued")
                       .order_by(ForecastJob.created_at).limit(1).with_for_update(skip_locked=True))
        if job is None:
            return None
        job.status, job.started_at, job.progress = "running", _now(), "starting"
        s.flush()
        s.expunge(job)
        return job


def _set_progress(factory: sessionmaker, job_id: str, text: str) -> None:
    with factory.begin() as s:
        s.execute(update(ForecastJob).where(ForecastJob.id == job_id).values(progress=text[:256]))


def process(factory: sessionmaker, job: ForecastJob) -> None:
    req = job.request
    log.info("job %s: %s", job.id, req)
    try:
        batch, outcomes = run_forecasts(
            factory, req["symbols"], req.get("models"), horizon=req.get("horizon", 1),
            evaluate_test=False, batch_id=job.id,  # API jobs never open the sealed test set
            on_progress=lambda text: _set_progress(factory, job.id, text))
        summary = {o.symbol: {"status": o.status, "message": o.message, "run_ids": o.run_ids} for o in outcomes}
        failed = [o.symbol for o in outcomes if o.status != "done"]
        status = "failed" if failed and len(failed) == len(outcomes) else "succeeded"
        error = f"failed or skipped: {', '.join(failed)}" if failed else None
        values = dict(status=status, batch_id=batch, result=summary, error=error, progress="finished")
    except Exception as exc:
        log.exception("job %s crashed", job.id)
        values = dict(status="failed", error=f"{type(exc).__name__}: {exc}"[:2000], progress="crashed")
    with factory.begin() as s:
        s.execute(update(ForecastJob).where(ForecastJob.id == job.id).values(finished_at=_now(), **values))


def run(factory: sessionmaker, once: bool = False, poll_seconds: float = 2.0) -> int:
    stale = fail_stale_jobs(factory)
    if stale:
        log.warning("marked %d stale running job(s) as failed", stale)
    processed = 0
    while True:
        job = claim_next(factory)
        if job is not None:
            process(factory, job)
            processed += 1
        if once:
            return processed
        if job is None:
            time.sleep(poll_seconds)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--once", action="store_true")
    p.add_argument("--poll", type=float, default=2.0)
    p.add_argument("--no-market", action="store_true", help="don't run the daily market fetch")
    p.add_argument("--database-url")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from finsight.db.session import make_engine, make_session_factory
    factory = make_session_factory(make_engine(args.database_url))
    log.info("worker started; polling every %.1fs", args.poll)
    if not args.once and not args.no_market:
        # Its own thread, so a long training job can't delay the daily market fetch.
        from finsight.market.service import run_forever
        threading.Thread(target=run_forever, args=(factory,), name="market", daemon=True).start()
    try:
        run(factory, once=args.once, poll_seconds=args.poll)
    except KeyboardInterrupt:
        log.info("worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
