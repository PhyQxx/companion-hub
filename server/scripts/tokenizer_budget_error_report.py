"""Read-only per-endpoint budget error report from settled model reservations.

Queries ``model_reservation`` rows in state ``settled`` with known actual
usage from ``ARIA_DATABASE_URL`` (or ``--database-url``) and prints ratio and
absolute-error quantiles per endpoint. Token counts and model names only; no
message content, no writes, no network beyond the database connection.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.harness.calibration import BudgetSample, budget_error_report

QUERY = text(
    "SELECT endpoint, reserved_tokens, actual_tokens, created_at "
    "FROM model_reservation WHERE state = 'settled' AND actual_tokens IS NOT NULL"
)


async def load_samples(url: str) -> dict[str, object]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            rows = (await connection.execute(QUERY)).all()
    finally:
        await engine.dispose()
    grouped: dict[str, list[BudgetSample]] = defaultdict(list)
    days: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        grouped[row.endpoint].append(
            BudgetSample(reserved_tokens=row.reserved_tokens, actual_tokens=row.actual_tokens)
        )
        days[row.endpoint].append(row.created_at.date().isoformat())
    report: dict[str, object] = {}
    for endpoint in sorted(grouped):
        report[endpoint] = {
            "first_day": min(days[endpoint]),
            "last_day": max(days[endpoint]),
            **budget_error_report(grouped[endpoint]),
        }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.getenv("ARIA_DATABASE_URL"))
    args = parser.parse_args()
    if not args.database_url:
        print("database_url_missing", file=sys.stderr)
        return 2
    try:
        report = asyncio.run(load_samples(args.database_url))
    except Exception as error:
        # Connection errors can embed credentials; print the type only.
        print(type(error).__name__, file=sys.stderr)
        return 2
    if not report:
        print("no_settled_reservations_with_actual_usage", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
