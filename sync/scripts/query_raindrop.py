#!/usr/bin/env python3

import json
import os
import sys
import time
from typing import Any

import requests
from dotenv import load_dotenv

from normalise import canonical_url, url_warnings


DEFAULT_ACADEMIC_SOURCES_ID = "72149397"
DEFAULT_ACADEMIC_SOURCES_NAME = "Academic Sources"
DEFAULT_SYNC_TO_ZOTERO_TAG = "_zs"
DEFAULT_FIX_URL_TAG = "_fixurl"
DEFAULT_SYNC_CONTROL_TAGS = {DEFAULT_SYNC_TO_ZOTERO_TAG, DEFAULT_FIX_URL_TAG}
DEFAULT_CONTROL_TAG_PREFIX = "_"
DEFAULT_PROJECT_TAG_PREFIX = "proj_"


def raindrop_headers() -> dict[str, str]:
    token = os.getenv("RAINDROP_TOKEN")

    if not token:
        raise RuntimeError("Missing RAINDROP_TOKEN")

    return {
        "Authorization": f"Bearer {token}",
    }


def academic_sources_id() -> str:
    return os.getenv(
        "RAINDROP_ACADEMIC_SOURCES_ID",
        os.getenv("RAINDROP_COLLECTION_ID", DEFAULT_ACADEMIC_SOURCES_ID),
    )


def academic_sources_name() -> str:
    return os.getenv(
        "RAINDROP_ACADEMIC_SOURCES_NAME",
        os.getenv("RAINDROP_COLLECTION_NAME", DEFAULT_ACADEMIC_SOURCES_NAME),
    )


def sync_to_zotero_tag() -> str:
    """
    The Raindrop tag that marks an item as eligible for promotion into Zotero.
    """
    return os.getenv("RAINDROP_SYNC_TO_ZOTERO_TAG", DEFAULT_SYNC_TO_ZOTERO_TAG)


def sync_control_tags() -> set[str]:
    """
    Tags used as sync instructions rather than descriptive metadata.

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

    return DEFAULT_SYNC_CONTROL_TAGS | {sync_to_zotero_tag()} | configured


def control_tag_prefix() -> str:
    """
    Tags beginning with this prefix are treated as operational/control tags
    and are not copied between systems.
    """
    return os.getenv("SYNC_CONTROL_TAG_PREFIX", DEFAULT_CONTROL_TAG_PREFIX)


def project_tag_prefix() -> str:
    """
    Tags with this prefix currently promote a Raindrop item to Zotero.

    For now they behave like _zs, while remaining descriptive tags that are
    copied across. Later these can map to Zotero collections.
    """
    return os.getenv("RAINDROP_PROJECT_TAG_PREFIX", DEFAULT_PROJECT_TAG_PREFIX)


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


def unique_warning_records(warnings: list[dict[str, str]]) -> list[dict[str, str]]:
    seen = set()
    unique = []

    for warning in warnings:
        key = (warning.get("name") or warning.get("code"), warning.get("message"))

        if key in seen:
            continue

        unique.append(warning)
        seen.add(key)

    return unique


def normalise_raindrop_tags(raw_tags: Any) -> list[str]:
    """
    Raindrop normally returns tags as a list of strings. This function keeps the
    script robust if an unexpected shape appears.
    """
    if not raw_tags:
        return []

    if not isinstance(raw_tags, list):
        return []

    cleaned = []

    for tag in raw_tags:
        tag_name = clean_tag_name(tag)

        if tag_name:
            cleaned.append(tag_name)

    return unique_preserving_order(cleaned)


def clean_tags_for_copy(tags: list[str]) -> list[str]:
    """
    Return only descriptive tags that are safe to copy to Zotero.

    Control tags are deliberately excluded. This prevents an operational marker
    such as _zs from becoming ordinary metadata in Zotero.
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


def project_tags(tags: list[str]) -> list[str]:
    prefix = project_tag_prefix()

    if not prefix:
        return []

    return unique_preserving_order([
        tag
        for tag in tags
        if tag.startswith(prefix)
    ])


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


def fetch_raindrops_from_collection(collection_id: str) -> list[dict[str, Any]]:
    url = f"https://api.raindrop.io/rest/v1/raindrops/{collection_id}"

    page = 0
    per_page = 50
    all_items: list[dict[str, Any]] = []

    while True:
        response = requests.get(
            url,
            headers=raindrop_headers(),
            params={
                "page": page,
                "perpage": per_page,
            },
            timeout=30,
        )

        if response.status_code == 429:
            retry_after = int(response.headers.get("Retry-After", "30"))
            time.sleep(retry_after)
            continue

        response.raise_for_status()

        payload = response.json()
        batch = payload.get("items", [])

        if not batch:
            break

        all_items.extend(batch)

        if len(batch) < per_page:
            break

        page += 1

    return all_items


def item_collection_id(item: dict[str, Any]) -> str | None:
    """
    Raindrop items normally include collection metadata. We keep this permissive
    because the exact shape can vary between contexts.
    """
    collection = item.get("collection")

    if isinstance(collection, dict):
        value = collection.get("$id") or collection.get("id")
        if value is not None:
            return str(value)

    for key in ("collectionId", "collection_id"):
        value = item.get(key)
        if value is not None:
            return str(value)

    return None


def simplify_raindrop_item(
    item: dict[str, Any],
    *,
    fetched_from_collection_id: str,
    fetched_from_collection_name: str,
    academic_collection_id: str,
) -> dict[str, Any]:
    item_id = item.get("_id")
    title = item.get("title") or ""
    link = item.get("link")
    excerpt = item.get("excerpt") or item.get("note") or ""
    tags = normalise_raindrop_tags(item.get("tags"))
    fingerprint = canonical_url(link)
    warnings = url_warnings(link)
    has_fix_url_tag = DEFAULT_FIX_URL_TAG in tags
    promotion_tag = sync_to_zotero_tag()
    actual_collection_id = item_collection_id(item) or fetched_from_collection_id

    in_academic_sources = (
        fetched_from_collection_id == academic_collection_id
        or actual_collection_id == academic_collection_id
    )
    tagged_for_zotero = promotion_tag in tags
    project_tag_names = project_tags(tags)
    tagged_for_project = bool(project_tag_names)
    eligible_for_zotero = bool(
        fingerprint and (in_academic_sources or tagged_for_zotero or tagged_for_project)
    )

    sync_reasons = []
    if in_academic_sources:
        sync_reasons.append("In Academic Sources")
    if tagged_for_zotero:
        sync_reasons.append(f"Tagged {promotion_tag}")
    for tag in project_tag_names:
        sync_reasons.append(f"Project tag {tag}")

    return {
        "source": "raindrop",
        "id": str(item_id),
        "type": item.get("type"),
        "title": title,
        "url": link,
        "excerpt": excerpt,
        "tags": tags,
        "copyable_tags": clean_tags_for_copy(tags),
        "excluded_control_tags": excluded_control_tags(tags),
        "fingerprint": fingerprint,
        "syncable": fingerprint is not None,
        "url_warnings": warnings,
        "needs_url_fix": bool(warnings),
        "fix_url_tag": DEFAULT_FIX_URL_TAG,
        "has_fix_url_tag": has_fix_url_tag,
        "should_add_fix_url_tag": bool(warnings and not has_fix_url_tag),
        "in_academic_sources": in_academic_sources,
        "sync_to_zotero": tagged_for_zotero,
        "sync_to_zotero_tag": promotion_tag,
        "sync_to_zotero_from_project": tagged_for_project,
        "project_tags": project_tag_names,
        "eligible_for_zotero": eligible_for_zotero,
        "sync_reasons": sync_reasons,
        "source_collection_id": actual_collection_id,
        "source_collection_name": (
            fetched_from_collection_name
            if fetched_from_collection_id == actual_collection_id
            else "Unknown / from all Raindrops query"
        ),
        "fetched_from_collection_id": fetched_from_collection_id,
        "fetched_from_collection_name": fetched_from_collection_name,
        "skip_reason": None if fingerprint else "No URL",
    }


def merge_items_by_fingerprint_or_id(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Merge the Academic Sources fetch and the all-Raindrops fetch.

    Prefer fingerprint de-duplication because that is the sync identity. Fall
    back to the Raindrop ID if an item has no usable fingerprint.
    """
    merged: dict[str, dict[str, Any]] = {}

    for item in items:
        key = item.get("fingerprint") or f"raindrop-id:{item.get('id')}"

        if key not in merged:
            merged[key] = item
            continue

        existing = merged[key]

        existing["tags"] = unique_preserving_order(
            (existing.get("tags") or []) + (item.get("tags") or [])
        )
        existing["copyable_tags"] = clean_tags_for_copy(existing["tags"])
        existing["excluded_control_tags"] = excluded_control_tags(existing["tags"])
        existing["url_warnings"] = unique_warning_records(
            (existing.get("url_warnings") or []) + (item.get("url_warnings") or [])
        )
        existing["needs_url_fix"] = bool(existing["url_warnings"])
        existing["has_fix_url_tag"] = bool(
            existing.get("has_fix_url_tag") or item.get("has_fix_url_tag")
        )
        existing["should_add_fix_url_tag"] = bool(
            existing["needs_url_fix"] and not existing["has_fix_url_tag"]
        )
        existing["in_academic_sources"] = bool(
            existing.get("in_academic_sources") or item.get("in_academic_sources")
        )
        existing["sync_to_zotero"] = bool(
            existing.get("sync_to_zotero") or item.get("sync_to_zotero")
        )
        existing["project_tags"] = unique_preserving_order(
            (existing.get("project_tags") or []) + (item.get("project_tags") or [])
        )
        existing["sync_to_zotero_from_project"] = bool(existing["project_tags"])
        existing["eligible_for_zotero"] = bool(
            existing.get("syncable")
            and (
                existing.get("in_academic_sources")
                or existing.get("sync_to_zotero")
                or existing.get("sync_to_zotero_from_project")
            )
        )
        existing["sync_reasons"] = unique_preserving_order(
            (existing.get("sync_reasons") or []) + (item.get("sync_reasons") or [])
        )

        if not existing.get("source_collection_id") and item.get("source_collection_id"):
            existing["source_collection_id"] = item.get("source_collection_id")

    return list(merged.values())


def main() -> int:
    load_dotenv()

    try:
        academic_id = academic_sources_id()
        academic_name = academic_sources_name()

        # First fetch the collection whose entire contents are eligible.
        academic_raw = fetch_raindrops_from_collection(academic_id)
        academic_items = [
            simplify_raindrop_item(
                item,
                fetched_from_collection_id=academic_id,
                fetched_from_collection_name=academic_name,
                academic_collection_id=academic_id,
            )
            for item in academic_raw
        ]

        # Then fetch all non-trash raindrops. The full all-Raindrops set must be
        # included in the output, not just promoted items, because the dry-run
        # uses the Raindrop payload for presence checks as well as eligibility
        # checks. In other words: if a Zotero item already exists anywhere in
        # Raindrop, we should not propose creating a duplicate in Academic Sources.
        all_raw = fetch_raindrops_from_collection("0")
        all_simplified = [
            simplify_raindrop_item(
                item,
                fetched_from_collection_id="0",
                fetched_from_collection_name="All Raindrops except Trash",
                academic_collection_id=academic_id,
            )
            for item in all_raw
        ]
        promoted_items = [
            item
            for item in all_simplified
            if item["sync_to_zotero"] or item["sync_to_zotero_from_project"]
        ]

        # Keep all Raindrop items in the payload for presence matching, while
        # letting `eligible_for_zotero` decide which items may be created in Zotero.
        simplified = merge_items_by_fingerprint_or_id(academic_items + all_simplified)

        print(json.dumps({
            "source": "raindrop",
            "mode": "inclusive_or",
            "academic_sources_collection_id": academic_id,
            "academic_sources_collection_name": academic_name,
            "sync_to_zotero_tag": sync_to_zotero_tag(),
            "project_tag_prefix": project_tag_prefix(),
            "sync_rule": "in_academic_sources OR sync_to_zotero tag OR project tag",
            "academic_sources_count": len(academic_items),
            "all_raindrops_count": len(all_simplified),
            "tagged_for_zotero_count": sum(1 for item in all_simplified if item["sync_to_zotero"]),
            "project_tagged_for_zotero_count": sum(1 for item in all_simplified if item["sync_to_zotero_from_project"]),
            "count": len(simplified),
            "syncable_count": sum(1 for item in simplified if item["syncable"]),
            "needs_url_fix_count": sum(1 for item in simplified if item["needs_url_fix"]),
            "should_add_fix_url_tag_count": sum(1 for item in simplified if item["should_add_fix_url_tag"]),
            "eligible_for_zotero_count": sum(1 for item in simplified if item["eligible_for_zotero"]),
            "items_with_tags_count": sum(1 for item in simplified if item["tags"]),
            "items_with_copyable_tags_count": sum(1 for item in simplified if item["copyable_tags"]),
            "sync_control_tags": sorted(sync_control_tags()),
            "control_tag_prefix": control_tag_prefix(),
            "items": simplified,
        }, indent=2, ensure_ascii=False))

        return 0

    except Exception as exc:
        print(f"Error querying Raindrop: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
