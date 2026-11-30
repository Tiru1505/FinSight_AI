"""Whole-market daily data from the terminal. The worker does this automatically.

    finsight-market fetch --market india       # fetch, store and review the latest session now
    finsight-market status
    finsight-market names india EQUITY_L.csv   # add company names from a list you downloaded
    finsight-market purge --market usa         # delete a market's data (e.g. when a licence ends)
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
from pathlib import Path

from sqlalchemy import delete, func, select, update


def main(argv: list[str] | None = None) -> int:
    from finsight.db.models import ListedCompany, MarketFetch, MarketReview
    from finsight.db.session import make_engine, make_session_factory
    from finsight.market.service import MARKETS, configured, latest_session, run_fetch

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("fetch", "purge"):
        sub.add_parser(name).add_argument("--market", choices=MARKETS, required=True)
    sub.add_parser("status")
    n = sub.add_parser("names")
    n.add_argument("market", choices=MARKETS)
    n.add_argument("csv", type=Path)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    factory = make_session_factory(make_engine())

    if args.cmd == "fetch":
        fid = run_fetch(factory, args.market, requested_by="terminal", refresh=True)
        with factory() as s:
            f = s.get(MarketFetch, fid)
            print(f"{f.status} {f.session_date or ''} listed={f.listed} received={f.received} {f.message or ''}")
            return 1 if f.status == "failed" else 0
    if args.cmd == "status":
        with factory() as s:
            for m in MARKETS:
                n_co = s.scalar(select(func.count()).select_from(ListedCompany).where(ListedCompany.market == m, ListedCompany.is_active))
                print(f"{m:<6} {'ready' if configured(m) else 'no API key':<11} companies {n_co:>6}  latest {latest_session(s, m) or 'none'}")
    elif args.cmd == "names":
        with args.csv.open(encoding="utf-8-sig", newline="") as fh:
            rows = {k.strip().upper(): v.strip() for r in csv.reader(fh) if len(r) >= 2 for k, v in [(r[0], r[1])]}
        with factory.begin() as s:
            done = 0
            for c in s.scalars(select(ListedCompany).where(ListedCompany.market == args.market)):
                if name := rows.get(c.symbol):
                    c.name, done = name[:256], done + 1
        print(f"named {done} companies")
    else:
        if input(f"Delete ALL {args.market} whole-market data? Type 'delete' to continue: ") != "delete":
            print("cancelled")
            return 1
        with factory.begin() as s:
            s.execute(delete(MarketReview).where(MarketReview.market == args.market))
            s.execute(delete(MarketFetch).where(MarketFetch.market == args.market))
            s.execute(delete(ListedCompany).where(ListedCompany.market == args.market))
        print("deleted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
