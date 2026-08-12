#!/usr/bin/env python3

import json
import os
import re
import sys
import time
from typing import Any

import requests
from dotenv import load_dotenv

from normalise import canonical_url, url_warnings


DEFAULT_FIX_URL_TAG = "_fixurl"
DEFAULT_SYNC_CONTROL_TAGS = {"_zs", DEFAULT_FIX_URL_TAG}
DEFAULT_CONTROL_TAG_PREFIX = "_"


def zotero_headers() -> dict[str, str]:
    api_key = os.getenv("ZOTERO_API_KEY")

    if not api_key:
        raise RuntimeError("Missing ZOTERO_API_KEY")

    return {
        "Zotero-API-Key": api_key,
        "Zotero-API-Version": "3",
    }


def sync_control_tags() -> set[str]:
    """
    Tags that are used as sync instructions rather than descriptive metadata.

    Default:
      _zs = mark a Raindrop item for sync to Zotero

    You can add more in .env, for example:
      SYNC_CONTROL_TAGS=_zs,_private,_review
    """
    raw = os.getenv("SYNC_CONTROL_TAGS", "")

    configured = {
        tag.strip()
        for tag in raw.split(",")
        if tag.strip()
    }

    return DEFAULT_SYNC_CONTROL_TAGS | configured


def control_tag_prefix() -> str:
    """
    Tags beginning with this prefix are treated as operational/control tags
    and are not copied between systems.
    """
    return os.getenv("SYNC_CONTROL_TAG_PREFIX", DEFAULT_CONTROL_TAG_PREFIX)


def clean_tag_name(tag: Any) -> str | None:
    if tag is None:
        return None

    tag_name = str(tag).strip()

    if not tag_name:
        return None

    return tag_name


def unique_preserving_order(tags: list[str]) -> list[str]:
    seen = set()
    unique = []

    for tag in tags:
        if tag in seen:
            continue

        unique.append(tag)
        seen.add(tag)

    return unique


def clean_tags_for_copy(tags: list[str]) -> list[str]:
    """
    Return only descriptive tags that are safe to copy to Raindrop.

    Control tags are deliberately excluded. This prevents an operational marker
    such as _zs from becoming ordinary metadata elsewhere.
    """
    control_tags = sync_control_tags()
    prefix = control_tag_prefix()

    cleaned = []

    for tag in tags:
        tag_name = clean_tag_name(tag)

        if not tag_name:
            continue

        if tag_name in control_tags:
            continue

        if prefix and tag_name.startswith(prefix):
            continue

        cleaned.append(tag_name)

    return unique_preserving_order(cleaned)


def excluded_control_tags(tags: list[str]) -> list[str]:
    """
    Return the tags that were excluded because they look operational.
    """
    control_tags = sync_control_tags()
    prefix = control_tag_prefix()

    excluded = []

    for tag in tags:
        tag_name = clean_tag_name(tag)

        if not tag_name:
            continue

        if tag_name in control_tags or (prefix and tag_name.startswith(prefix)):
            excluded.append(tag_name)

    return unique_preserving_order(excluded)


def fetch_zotero_top_items() -> list[dict[str, Any]]:
    user_id = os.getenv("ZOTERO_USER_ID")

    if not user_id:
        raise RuntimeError("Missing ZOTERO_USER_ID")

    base_url = f"https://api.zotero.org/users/{user_id}/items/top"

    start = 0
    limit = 100
    all_items: list[dict[str, Any]] = []

    while True:
        response = requests.get(
            base_url,
            headers=zotero_headers(),
            params={
                "format": "json",
                "limit": limit,
                "start": start,
            },
            timeout=30,
        )

        if response.status_code == 429:
            retry_after = int(response.headers.get("Retry-After", "30"))
            time.sleep(retry_after)
            continue

        response.raise_for_status()

        batch = response.json()

        if not batch:
            break

        all_items.extend(batch)

        if len(batch) < limit:
            break

        start += limit

    return all_items


def zotero_tag_records(data: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Zotero returns tags as objects, usually:
      {"tag": "example"}
    or sometimes with a type field.

    We preserve the type field in case it becomes useful later, but the dry-run
    scripts can simply use the plain "tags" or "copyable_tags" lists.
    """
    records = []

    for tag_obj in data.get("tags", []):
        if isinstance(tag_obj, dict):
            tag_name = clean_tag_name(tag_obj.get("tag"))

            if not tag_name:
                continue

            records.append({
                "tag": tag_name,
                "type": tag_obj.get("type"),
            })
        else:
            tag_name = clean_tag_name(tag_obj)

            if tag_name:
                records.append({
                    "tag": tag_name,
                    "type": None,
                })

    return records


def zotero_tag_names(data: dict[str, Any]) -> list[str]:
    return unique_preserving_order([
        record["tag"]
        for record in zotero_tag_records(data)
        if record.get("tag")
    ])


def zotero_date_year(raw_date: Any) -> str | None:
    if raw_date is None:
        return None

    text = str(raw_date).strip()
    if not text:
        return None

    match = re.search(r"\b((?:19|20)\d{2})\b", text)
    if not match:
        return None

    return match.group(1)


def simplify_zotero_item(wrapper: dict[str, Any]) -> dict[str, Any] | None:
    data = wrapper.get("data", {})

    zotero_key = data.get("key")
    item_type = data.get("itemType")
    title = data.get("title") or ""
    url = data.get("url")
    doi = data.get("DOI") or data.get("doi")
    isbn = data.get("ISBN") or data.get("isbn")
    raw_date = data.get("date")
    collection_keys = unique_preserving_order([
        str(value).strip()
        for value in (data.get("collections") or [])
        if str(value).strip()
    ])
    tag_names = zotero_tag_names(data)

    comparison_url = url

    if doi and not comparison_url:
        comparison_url = f"https://doi.org/{doi}"

    fingerprint = canonical_url(comparison_url)
    warnings = url_warnings(comparison_url)
    has_fix_url_tag = DEFAULT_FIX_URL_TAG in tag_names
    has_url = bool(url)

    base_item = {
        "source": "zotero",
        "id": zotero_key,
        "type": item_type,
        "title": title,
        "url": url,
        "comparison_url": comparison_url,
        "has_url": has_url,
        "doi": doi,
        "isbn": isbn,
        "date": raw_date,
        "date_year": zotero_date_year(raw_date),
        "collection_keys": collection_keys,
        "tags": tag_names,
        "tag_records": zotero_tag_records(data),
        "copyable_tags": clean_tags_for_copy(tag_names),
        "excluded_control_tags": excluded_control_tags(tag_names),
        "fingerprint": fingerprint,
        "url_warnings": warnings,
        "needs_url_fix": bool(warnings),
        "fix_url_tag": DEFAULT_FIX_URL_TAG,
        "has_fix_url_tag": has_fix_url_tag,
        "should_add_fix_url_tag": bool(warnings and not has_fix_url_tag),
    }

    if not fingerprint:
        return {
            **base_item,
            "syncable": False,
            "skip_reason": "No URL or DOI",
        }

    return {
        **base_item,
        "syncable": True,
        "skip_reason": None,
    }


def main() -> int:
    load_dotenv()

    try:
        raw_items = fetch_zotero_top_items()
        simplified = [simplify_zotero_item(item) for item in raw_items]
        simplified = [item for item in simplified if item is not None]

        print(json.dumps({
            "source": "zotero",
            "count": len(simplified),
            "syncable_count": sum(1 for item in simplified if item["syncable"]),
            "items_with_url_count": sum(1 for item in simplified if item["has_url"]),
            "needs_url_fix_count": sum(1 for item in simplified if item["needs_url_fix"]),
            "should_add_fix_url_tag_count": sum(1 for item in simplified if item["should_add_fix_url_tag"]),
            "items_with_tags_count": sum(1 for item in simplified if item["tags"]),
            "items_with_copyable_tags_count": sum(1 for item in simplified if item["copyable_tags"]),
            "sync_control_tags": sorted(sync_control_tags()),
            "control_tag_prefix": control_tag_prefix(),
            "items": simplified,
        }, indent=2, ensure_ascii=False))

        return 0

    except Exception as exc:
        print(f"Error querying Zotero: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
