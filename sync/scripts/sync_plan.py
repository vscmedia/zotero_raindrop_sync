#!/usr/bin/env python3

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from normalise import url_warnings

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib


ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent if ROOT.name == "scripts" else ROOT
FIX_URL_TAG = "_fixurl"
DEFAULT_PROJECT_TAG_PREFIX = "proj_"
DEFAULT_ZOTERO_SYNC_INBOX_NAME = "Sync Inbox"
DEFAULT_ZOTERO_SYNC_INBOX_KEY = "7RW335N6"
DEFAULT_RAINDROP_SYNC_INBOX_NAME = "Sync Inbox"
DEFAULT_RAINDROP_SYNC_INBOX_ID = "72262858"
DEFAULT_SYNC_CONFIG_RELATIVE_PATH = "config/sync_projects.toml"


def project_tag_prefix() -> str:
    return os.getenv("RAINDROP_PROJECT_TAG_PREFIX", DEFAULT_PROJECT_TAG_PREFIX)


def zotero_sync_inbox_name() -> str:
    return os.getenv("ZOTERO_SYNC_INBOX_NAME", DEFAULT_ZOTERO_SYNC_INBOX_NAME)


def zotero_sync_inbox_key() -> str:
    return os.getenv("ZOTERO_SYNC_INBOX_KEY", DEFAULT_ZOTERO_SYNC_INBOX_KEY)


def raindrop_sync_inbox_name() -> str:
    return os.getenv("RAINDROP_SYNC_INBOX_NAME", DEFAULT_RAINDROP_SYNC_INBOX_NAME)


def raindrop_sync_inbox_id() -> str:
    return os.getenv("RAINDROP_SYNC_INBOX_ID", DEFAULT_RAINDROP_SYNC_INBOX_ID)


def sync_config_path() -> Path:
    raw_path = os.getenv("SYNC_CONFIG_PATH", DEFAULT_SYNC_CONFIG_RELATIVE_PATH)
    path = Path(raw_path)

    if path.is_absolute():
        return path

    return PROJECT_ROOT / path


def run_json_script(script_name: str) -> dict[str, Any]:
    script_path = ROOT / script_name

    result = subprocess.run(
        [sys.executable, str(script_path)],
        check=False,
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        raise RuntimeError(f"{script_name} failed:\n{result.stderr.strip()}")

    return json.loads(result.stdout)


def load_json_file(path: str) -> dict[str, Any]:
    file_path = Path(path)

    if not file_path.is_absolute():
        file_path = PROJECT_ROOT / file_path

    with open(file_path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def default_sync_config() -> dict[str, Any]:
    return {
        "zotero_sync_inbox": {
            "name": zotero_sync_inbox_name(),
            "key": zotero_sync_inbox_key(),
        },
        "raindrop_sync_inbox": {
            "id": raindrop_sync_inbox_id(),
            "name": raindrop_sync_inbox_name(),
        },
        "projects": [],
    }


def load_sync_config() -> dict[str, Any]:
    path = sync_config_path()

    if not path.exists():
        return default_sync_config()

    if path.suffix.lower() == ".json":
        with open(path, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
    else:
        with open(path, "rb") as handle:
            loaded = tomllib.load(handle)

    config = default_sync_config()

    if isinstance(loaded.get("zotero_sync_inbox"), dict):
        config["zotero_sync_inbox"].update(loaded["zotero_sync_inbox"])

    if isinstance(loaded.get("raindrop_sync_inbox"), dict):
        config["raindrop_sync_inbox"].update(loaded["raindrop_sync_inbox"])

    if isinstance(loaded.get("projects"), list):
        config["projects"] = loaded["projects"]

    return config


def load_payloads(
    *,
    from_files: bool,
    zotero_file: str,
    raindrop_file: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if from_files:
        return load_json_file(zotero_file), load_json_file(raindrop_file)

    return run_json_script("query_zotero.py"), run_json_script("query_raindrop.py")


def is_syncable(item: dict[str, Any]) -> bool:
    return bool(item.get("syncable") and item.get("fingerprint"))


def item_url_warnings(item: dict[str, Any]) -> list[dict[str, str]]:
    warnings = item.get("url_warnings")

    if warnings is not None:
        return warnings

    return url_warnings(item.get("url"))


def item_has_literal_url(item: dict[str, Any]) -> bool:
    if "has_url" in item:
        return bool(item.get("has_url"))

    raw_url = item.get("url")
    if not raw_url:
        return False

    doi = item.get("doi")
    if doi and raw_url == f"https://doi.org/{doi}":
        return False

    return True


def item_needs_url_fix(item: dict[str, Any]) -> bool:
    if "needs_url_fix" in item:
        return bool(item.get("needs_url_fix"))

    return bool(item_url_warnings(item))


def item_has_fix_url_tag(item: dict[str, Any]) -> bool:
    if "has_fix_url_tag" in item:
        return bool(item.get("has_fix_url_tag"))

    return FIX_URL_TAG in (item.get("tags") or [])


def item_should_add_fix_url_tag(item: dict[str, Any]) -> bool:
    if "should_add_fix_url_tag" in item:
        return bool(item.get("should_add_fix_url_tag"))

    return item_needs_url_fix(item) and not item_has_fix_url_tag(item)


def item_project_tags(item: dict[str, Any]) -> list[str]:
    if "project_tags" in item:
        return item.get("project_tags") or []

    return [
        tag
        for tag in (item.get("tags") or [])
        if tag.startswith(project_tag_prefix())
    ]


def item_syncs_to_zotero_from_project(item: dict[str, Any]) -> bool:
    if "sync_to_zotero_from_project" in item:
        return bool(item.get("sync_to_zotero_from_project"))

    return bool(item_project_tags(item))


def item_zotero_collection_keys(item: dict[str, Any]) -> list[str]:
    if "collection_keys" in item:
        return unique_preserving_order([
            str(value).strip()
            for value in (item.get("collection_keys") or [])
            if str(value).strip()
        ])

    raw_values = item.get("collections") or item.get("collection_ids") or []

    return unique_preserving_order([
        str(value).strip()
        for value in raw_values
        if str(value).strip()
    ])


def configured_projects(sync_config: dict[str, Any]) -> list[dict[str, str]]:
    projects: list[dict[str, str]] = []

    for raw_project in sync_config.get("projects", []):
        if not isinstance(raw_project, dict):
            continue

        raindrop_tag = str(raw_project.get("raindrop_tag") or "").strip()
        zotero_collection_key = str(
            raw_project.get("zotero_collection_key")
            or raw_project.get("zotero_collection_id")
            or ""
        ).strip()

        if not raindrop_tag:
            continue

        projects.append({
            "name": str(raw_project.get("name") or raindrop_tag).strip() or raindrop_tag,
            "status": str(raw_project.get("status") or "").strip(),
            "raindrop_tag": raindrop_tag,
            "zotero_collection_key": zotero_collection_key,
        })

    return projects


def configured_projects_by_raindrop_tag(sync_config: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {
        project["raindrop_tag"]: project
        for project in configured_projects(sync_config)
    }


def configured_projects_by_zotero_collection(sync_config: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {
        project["zotero_collection_key"]: project
        for project in configured_projects(sync_config)
        if project.get("zotero_collection_key")
    }


def configured_zotero_sync_inbox(sync_config: dict[str, Any]) -> dict[str, str]:
    inbox = sync_config.get("zotero_sync_inbox", {})

    return {
        "name": str(inbox.get("name") or zotero_sync_inbox_name()).strip() or zotero_sync_inbox_name(),
        "key": str(inbox.get("key") or zotero_sync_inbox_key()).strip() or zotero_sync_inbox_key(),
    }


def matched_projects_for_raindrop_item(
    item: dict[str, Any],
    sync_config: dict[str, Any],
) -> list[dict[str, str]]:
    by_tag = configured_projects_by_raindrop_tag(sync_config)

    return [
        by_tag[tag]
        for tag in item_project_tags(item)
        if tag in by_tag
    ]


def matched_projects_for_zotero_item(
    item: dict[str, Any],
    sync_config: dict[str, Any],
) -> list[dict[str, str]]:
    by_collection = configured_projects_by_zotero_collection(sync_config)

    return [
        by_collection[key]
        for key in item_zotero_collection_keys(item)
        if key in by_collection
    ]


def unique_preserving_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []

    for value in values:
        if value in seen:
            continue

        seen.add(value)
        unique.append(value)

    return unique


def year_tag_from_url(item: dict[str, Any]) -> str | None:
    raw_url = item.get("url")

    if not raw_url:
        return None

    path = urlparse(raw_url).path or ""

    for pattern in (
        r"/((?:19|20)\d{2})-\d{2}-\d{2}(?:/|$)",
        r"/((?:19|20)\d{2})/\d{2}/\d{2}(?:/|$)",
        r"/((?:19|20)\d{2})/\d{2}(?:/|$)",
        r"/((?:19|20)\d{2})(?:/|$)",
    ):
        match = re.search(pattern, path)

        if match:
            return match.group(1)

    return None


def year_tag_from_zotero_metadata(item: dict[str, Any]) -> str | None:
    year = item.get("date_year")

    if year:
        return str(year)

    raw_date = item.get("date")
    if not raw_date:
        return None

    match = re.search(r"\b((?:19|20)\d{2})\b", str(raw_date))
    if not match:
        return None

    return match.group(1)


def preferred_raindrop_year_tag(item: dict[str, Any]) -> str | None:
    return year_tag_from_zotero_metadata(item) or year_tag_from_url(item)


def raindrop_year_tag_for_zotero_date(item: dict[str, Any]) -> str | None:
    current_year_upper_bound = datetime.now().year + 20

    for tag in item.get("tags", []) or []:
        tag_text = str(tag).strip()

        if not re.fullmatch(r"\d{4}", tag_text):
            continue

        year = int(tag_text)
        if 1700 <= year <= current_year_upper_bound:
            return tag_text

    return None


def proposed_zotero_tags(item: dict[str, Any]) -> list[str]:
    tags = list(item.get("copyable_tags", []))

    if item_needs_url_fix(item) and FIX_URL_TAG not in tags:
        tags.append(FIX_URL_TAG)

    return unique_preserving_order(tags)


def proposed_raindrop_copyable_tags(
    item: dict[str, Any],
    sync_config: dict[str, Any],
) -> list[str]:
    tags = list(item.get("copyable_tags", []))
    project_tags = [
        project["raindrop_tag"]
        for project in matched_projects_for_zotero_item(item, sync_config)
        if project.get("raindrop_tag")
    ]
    year_tag = preferred_raindrop_year_tag(item)

    for project_tag in project_tags:
        if project_tag not in tags:
            tags.append(project_tag)

    if year_tag and year_tag not in tags:
        tags.append(year_tag)

    return unique_preserving_order(tags)


def proposed_raindrop_tags(
    item: dict[str, Any],
    sync_config: dict[str, Any],
) -> list[str]:
    tags = proposed_raindrop_copyable_tags(item, sync_config)

    if item_needs_url_fix(item) and FIX_URL_TAG not in tags:
        tags.append(FIX_URL_TAG)

    return unique_preserving_order(tags)


def proposed_control_tags(item: dict[str, Any]) -> list[str]:
    return [FIX_URL_TAG] if item_needs_url_fix(item) else []


def raindrop_eligible_for_zotero(item: dict[str, Any]) -> bool:
    if not is_syncable(item):
        return False

    return bool(
        item.get("eligible_for_zotero")
        or item.get("in_academic_sources")
        or item.get("sync_to_zotero")
        or item_syncs_to_zotero_from_project(item)
    )


def zotero_eligible_for_raindrop(item: dict[str, Any], mode: str) -> bool:
    if not is_syncable(item):
        return False

    if not item_has_literal_url(item):
        return False

    if mode == "none":
        return False

    if mode == "all":
        return True

    if mode == "tagged":
        tag = os.getenv("ZOTERO_SYNC_TO_RAINDROP_TAG", "_rs")
        return tag in (item.get("tags") or [])

    raise ValueError(f"Unknown Zotero -> Raindrop mode: {mode}")


def index_by_fingerprint(
    payload: dict[str, Any],
    predicate: Callable[[dict[str, Any]], bool],
) -> dict[str, list[dict[str, Any]]]:
    indexed: dict[str, list[dict[str, Any]]] = {}

    for item in payload.get("items", []):
        if not predicate(item):
            continue

        fingerprint = item.get("fingerprint")

        if not fingerprint:
            continue

        indexed.setdefault(fingerprint, []).append(item)

    return indexed


def first_item(index: dict[str, list[dict[str, Any]]], fingerprint: str) -> dict[str, Any]:
    return index[fingerprint][0]


def item_summary(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id"),
        "title": item.get("title"),
        "url": item.get("url"),
        "comparison_url": item.get("comparison_url"),
        "has_url": item_has_literal_url(item),
        "doi": item.get("doi"),
        "isbn": item.get("isbn"),
        "date": item.get("date"),
        "date_year": item.get("date_year"),
        "collection_keys": item_zotero_collection_keys(item),
        "tags": item.get("tags", []),
        "copyable_tags": item.get("copyable_tags", []),
        "excluded_control_tags": item.get("excluded_control_tags", []),
        "in_academic_sources": item.get("in_academic_sources"),
        "sync_to_zotero": item.get("sync_to_zotero"),
        "sync_to_zotero_from_project": item_syncs_to_zotero_from_project(item),
        "project_tags": item_project_tags(item),
        "eligible_for_zotero": item.get("eligible_for_zotero"),
        "sync_reasons": item.get("sync_reasons", []),
        "url_warnings": item_url_warnings(item),
        "needs_url_fix": item_needs_url_fix(item),
        "has_fix_url_tag": item_has_fix_url_tag(item),
        "should_add_fix_url_tag": item_should_add_fix_url_tag(item),
    }


def fix_url_action(item: dict[str, Any], system: str) -> dict[str, Any]:
    return {
        "action": f"tag_fixurl_in_{system}",
        "id": item.get("id"),
        "title": item.get("title"),
        "url": item.get("url"),
        "fingerprint": item.get("fingerprint"),
        "current_tags": item.get("tags", []),
        "proposed_tag": FIX_URL_TAG,
        "url_warnings": item_url_warnings(item),
    }


def zotero_item_targets_academic_sources(item: dict[str, Any]) -> bool:
    return bool(item.get("doi") or item.get("isbn"))


def proposed_zotero_destination(
    item: dict[str, Any],
    sync_config: dict[str, Any],
) -> dict[str, Any]:
    zotero_sync_inbox = configured_zotero_sync_inbox(sync_config)
    matched_projects = matched_projects_for_raindrop_item(item, sync_config)
    mapped_collection_keys = unique_preserving_order([
        project["zotero_collection_key"]
        for project in matched_projects
        if project.get("zotero_collection_key")
    ])

    if mapped_collection_keys:
        matched_project_names = unique_preserving_order([
            project["name"]
            for project in matched_projects
            if project.get("name")
        ])

        return {
            "matched_projects": matched_projects,
            "proposed_collection": ", ".join(matched_project_names) if matched_project_names else None,
            "proposed_collection_key": mapped_collection_keys[0],
            "proposed_collection_keys": mapped_collection_keys,
            "destination_reason": "Matched project tag to configured Zotero collection",
        }

    if item_project_tags(item):
        return {
            "matched_projects": matched_projects,
            "proposed_collection": zotero_sync_inbox["name"],
            "proposed_collection_key": zotero_sync_inbox["key"],
            "proposed_collection_keys": [zotero_sync_inbox["key"]],
            "destination_reason": "Project tag present but no configured Zotero collection; use Sync Inbox",
        }

    return {
        "matched_projects": matched_projects,
        "proposed_collection": zotero_sync_inbox["name"],
        "proposed_collection_key": zotero_sync_inbox["key"],
        "proposed_collection_keys": [zotero_sync_inbox["key"]],
        "destination_reason": "No project routing; use Sync Inbox",
    }


def proposed_raindrop_destination(
    item: dict[str, Any],
    raindrop_payload: dict[str, Any],
    sync_config: dict[str, Any],
) -> dict[str, Any]:
    matched_projects = matched_projects_for_zotero_item(item, sync_config)
    sync_inbox = sync_config.get("raindrop_sync_inbox", {})
    sync_inbox_id = str(sync_inbox.get("id") or raindrop_sync_inbox_id()).strip()
    sync_inbox_name_value = str(sync_inbox.get("name") or raindrop_sync_inbox_name()).strip() or raindrop_sync_inbox_name()

    if zotero_item_targets_academic_sources(item):
        return {
            "matched_projects": matched_projects,
            "proposed_collection": raindrop_payload.get("academic_sources_collection_name", "Academic Sources"),
            "proposed_collection_id": raindrop_payload.get("academic_sources_collection_id"),
            "destination_reason": "Item has DOI or ISBN",
        }

    if matched_projects:
        return {
            "matched_projects": matched_projects,
            "proposed_collection": sync_inbox_name_value,
            "proposed_collection_id": sync_inbox_id,
            "destination_reason": "Project-mapped item without DOI or ISBN; create in Raindrop Sync Inbox",
        }

    return {
        "matched_projects": matched_projects,
        "proposed_collection": sync_inbox_name_value,
        "proposed_collection_id": sync_inbox_id,
        "destination_reason": "No DOI or ISBN; use Raindrop Sync Inbox by default",
    }


def build_create_in_zotero_action(
    item: dict[str, Any],
    fingerprint: str,
    sync_config: dict[str, Any],
) -> dict[str, Any]:
    destination = proposed_zotero_destination(item, sync_config)
    proposed_date = raindrop_year_tag_for_zotero_date(item)

    return {
        "action": "create_in_zotero",
        "title": item.get("title"),
        "url": item.get("url"),
        "fingerprint": fingerprint,
        "source_id": item.get("id"),
        "source_collection": item.get("source_collection_name"),
        "source_collection_id": item.get("source_collection_id"),
        "source_tags": item.get("tags", []),
        "copyable_tags": item.get("copyable_tags", []),
        "excluded_control_tags": item.get("excluded_control_tags", []),
        "sync_reasons": item.get("sync_reasons", []),
        "project_tags": item_project_tags(item),
        "url_warnings": item_url_warnings(item),
        "needs_url_fix": item_needs_url_fix(item),
        "proposed_date": proposed_date,
        "proposed_date_source": "raindrop_year_tag" if proposed_date else None,
        "proposed_tags": proposed_zotero_tags(item),
        "proposed_control_tags": proposed_control_tags(item),
        "proposed_zotero_item_type": "webpage",
        **destination,
    }


def build_create_in_raindrop_action(
    item: dict[str, Any],
    fingerprint: str,
    raindrop_payload: dict[str, Any],
    sync_config: dict[str, Any],
) -> dict[str, Any]:
    metadata_year_tag = year_tag_from_zotero_metadata(item)
    url_year_tag = year_tag_from_url(item)
    year_tag = metadata_year_tag or url_year_tag
    destination = proposed_raindrop_destination(item, raindrop_payload, sync_config)
    matched_projects = destination.get("matched_projects", [])

    return {
        "action": "create_in_raindrop",
        "title": item.get("title"),
        "url": item.get("url"),
        "fingerprint": fingerprint,
        "source_id": item.get("id"),
        "source_doi": item.get("doi"),
        "source_isbn": item.get("isbn"),
        "source_has_url": item_has_literal_url(item),
        "source_date": item.get("date"),
        "source_date_year": item.get("date_year"),
        "source_collection_keys": item_zotero_collection_keys(item),
        "source_tags": item.get("tags", []),
        "copyable_tags": proposed_raindrop_copyable_tags(item, sync_config),
        "excluded_control_tags": item.get("excluded_control_tags", []),
        "url_warnings": item_url_warnings(item),
        "needs_url_fix": item_needs_url_fix(item),
        "matched_projects": matched_projects,
        "project_tags": unique_preserving_order([
            project["raindrop_tag"]
            for project in matched_projects
            if project.get("raindrop_tag")
        ]),
        "metadata_year_tag": metadata_year_tag,
        "url_year_tag": url_year_tag,
        "derived_year_tag": year_tag,
        "derived_year_tag_source": (
            "metadata" if metadata_year_tag
            else "url" if url_year_tag
            else None
        ),
        "proposed_tags": proposed_raindrop_tags(item, sync_config),
        "proposed_control_tags": proposed_control_tags(item),
        **destination,
    }


def build_sync_plan(
    zotero_payload: dict[str, Any],
    raindrop_payload: dict[str, Any],
    *,
    zotero_to_raindrop_mode: str,
) -> dict[str, Any]:
    sync_config = load_sync_config()

    zotero_present_index = index_by_fingerprint(zotero_payload, is_syncable)
    raindrop_present_index = index_by_fingerprint(raindrop_payload, is_syncable)

    raindrop_to_zotero_index = index_by_fingerprint(
        raindrop_payload,
        raindrop_eligible_for_zotero,
    )

    zotero_to_raindrop_index = index_by_fingerprint(
        zotero_payload,
        lambda item: zotero_eligible_for_raindrop(item, zotero_to_raindrop_mode),
    )

    zotero_present_keys = set(zotero_present_index.keys())
    raindrop_present_keys = set(raindrop_present_index.keys())
    raindrop_to_zotero_keys = set(raindrop_to_zotero_index.keys())
    zotero_to_raindrop_keys = set(zotero_to_raindrop_index.keys())

    overlap = sorted(zotero_present_keys & raindrop_present_keys)
    missing_from_zotero = sorted(raindrop_to_zotero_keys - zotero_present_keys)
    missing_from_raindrop = sorted(zotero_to_raindrop_keys - raindrop_present_keys)

    zotero_items_needing_fixurl = [
        item
        for item in zotero_payload.get("items", [])
        if item_should_add_fix_url_tag(item)
    ]
    raindrop_items_needing_fixurl = [
        item
        for item in raindrop_payload.get("items", [])
        if item_should_add_fix_url_tag(item)
    ]

    zotero_duplicates = {
        key: items
        for key, items in zotero_present_index.items()
        if len(items) > 1
    }

    raindrop_duplicates = {
        key: items
        for key, items in raindrop_present_index.items()
        if len(items) > 1
    }

    create_in_zotero = [
        build_create_in_zotero_action(
            first_item(raindrop_to_zotero_index, key),
            key,
            sync_config,
        )
        for key in missing_from_zotero
    ]

    create_in_raindrop = [
        build_create_in_raindrop_action(
            first_item(zotero_to_raindrop_index, key),
            key,
            raindrop_payload,
            sync_config,
        )
        for key in missing_from_raindrop
    ]

    tag_fixurl_in_zotero = [
        fix_url_action(item, "zotero")
        for item in zotero_items_needing_fixurl
    ]
    tag_fixurl_in_raindrop = [
        fix_url_action(item, "raindrop")
        for item in raindrop_items_needing_fixurl
    ]

    raindrop_tagged_for_zotero = raindrop_payload.get("tagged_for_zotero_count")
    if raindrop_tagged_for_zotero is None:
        raindrop_tagged_for_zotero = sum(
            1 for item in raindrop_payload.get("items", []) if item.get("sync_to_zotero")
        )

    raindrop_project_tagged_for_zotero = raindrop_payload.get("project_tagged_for_zotero_count")
    if raindrop_project_tagged_for_zotero is None:
        raindrop_project_tagged_for_zotero = sum(
            1
            for item in raindrop_payload.get("items", [])
            if item_syncs_to_zotero_from_project(item)
        )

    configured_project_list = configured_projects(sync_config)
    zotero_sync_inbox = configured_zotero_sync_inbox(sync_config)
    sync_inbox_config = sync_config.get("raindrop_sync_inbox", {})

    return {
        "summary": {
            "raindrop_to_zotero_mode": "inclusive_or",
            "raindrop_to_zotero_rule": "in_academic_sources OR sync_to_zotero tag OR project tag",
            "zotero_sync_inbox_name": zotero_sync_inbox["name"],
            "zotero_sync_inbox_key": zotero_sync_inbox["key"],
            "raindrop_sync_inbox_name": str(sync_inbox_config.get("name") or raindrop_sync_inbox_name()),
            "raindrop_sync_inbox_id": str(sync_inbox_config.get("id") or raindrop_sync_inbox_id()),
            "configured_projects_count": len(configured_project_list),
            "configured_projects": configured_project_list,
            "zotero_to_raindrop_mode": zotero_to_raindrop_mode,
            "zotero_total": zotero_payload.get("count"),
            "zotero_syncable": zotero_payload.get("syncable_count"),
            "zotero_eligible_for_raindrop": len(zotero_to_raindrop_index),
            "raindrop_total": raindrop_payload.get("count"),
            "raindrop_syncable": raindrop_payload.get("syncable_count"),
            "raindrop_academic_sources_collection_id": raindrop_payload.get("academic_sources_collection_id"),
            "raindrop_academic_sources_count": raindrop_payload.get("academic_sources_count"),
            "raindrop_sync_to_zotero_tag": raindrop_payload.get("sync_to_zotero_tag"),
            "raindrop_tagged_for_zotero": raindrop_tagged_for_zotero,
            "raindrop_project_tag_prefix": raindrop_payload.get("project_tag_prefix", project_tag_prefix()),
            "raindrop_project_tagged_for_zotero": raindrop_project_tagged_for_zotero,
            "raindrop_eligible_for_zotero": len(raindrop_to_zotero_index),
            "overlap": len(overlap),
            "would_create_in_zotero": len(create_in_zotero),
            "would_create_in_raindrop": len(create_in_raindrop),
            "would_tag_fixurl_in_zotero": len(tag_fixurl_in_zotero),
            "would_tag_fixurl_in_raindrop": len(tag_fixurl_in_raindrop),
            "zotero_duplicate_fingerprints": len(zotero_duplicates),
            "raindrop_duplicate_fingerprints": len(raindrop_duplicates),
        },
        "actions": {
            "create_in_zotero": create_in_zotero,
            "create_in_raindrop": create_in_raindrop,
            "tag_fixurl_in_zotero": tag_fixurl_in_zotero,
            "tag_fixurl_in_raindrop": tag_fixurl_in_raindrop,
        },
        "duplicates": {
            "zotero": {
                key: [item_summary(item) for item in items]
                for key, items in zotero_duplicates.items()
            },
            "raindrop": {
                key: [item_summary(item) for item in items]
                for key, items in raindrop_duplicates.items()
            },
        },
    }


def build_sync_report(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "summary": plan["summary"],
        "would_create_in_zotero": plan["actions"]["create_in_zotero"],
        "would_create_in_raindrop": plan["actions"]["create_in_raindrop"],
        "would_tag_fixurl": {
            "zotero": plan["actions"]["tag_fixurl_in_zotero"],
            "raindrop": plan["actions"]["tag_fixurl_in_raindrop"],
        },
        "duplicates": plan["duplicates"],
    }
