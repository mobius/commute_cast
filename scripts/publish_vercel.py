from __future__ import annotations

import argparse
import asyncio

from app.services import publish_daily_to_vercel


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish processed CommuteCast data to Vercel")
    parser.add_argument("--date", help="Recommendation date in YYYY-MM-DD; defaults to today")
    args = parser.parse_args()
    print(asyncio.run(publish_daily_to_vercel(args.date)))


if __name__ == "__main__":
    main()
