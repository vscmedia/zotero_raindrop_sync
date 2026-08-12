#!/usr/bin/env python3

import argparse
import json
import os
import sys

from dotenv import load_dotenv

from sync_plan import build_sync_plan, build_sync_report, load_payloads


def main() -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Dry-run comparison between Zotero and Raindrop.io."
    )

    parser.add_argument(
        "--from-files",
        action="store_true",
        help="Read JSON files instead of querying APIs.",
    )

    parser.add_argument(
        "--zotero-file",
        default="data/zotero.json",
        help="Path to saved Zotero JSON.",
    )

    parser.add_argument(
        "--raindrop-file",
        default="data/raindrop.json",
        help="Path to saved Raindrop JSON.",
    )

    parser.add_argument(
        "--zotero-to-raindrop",
        choices=["all", "tagged", "none"],
        default=os.getenv("ZOTERO_TO_RAINDROP_MODE", "all"),
        help=(
            "Which Zotero items are eligible for Raindrop creation. "
            "Default: all URL-bearing Zotero items."
        ),
    )

    args = parser.parse_args()

    try:
        zotero_payload, raindrop_payload = load_payloads(
            from_files=args.from_files,
            zotero_file=args.zotero_file,
            raindrop_file=args.raindrop_file,
        )
        plan = build_sync_plan(
            zotero_payload,
            raindrop_payload,
            zotero_to_raindrop_mode=args.zotero_to_raindrop,
        )

        print(json.dumps(build_sync_report(plan), indent=2, ensure_ascii=False))
        return 0

    except Exception as exc:
        print(f"Dry run failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
