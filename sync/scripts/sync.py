#!/usr/bin/env python3

import argparse
import json
import math
import os
import sys
import time
import uuid
from typing import Any

import requests
from dotenv import load_dotenv

from sync_plan import FIX_URL_TAG, build_sync_plan, build_sync_report, load_payloads


DEFAULT_ZOTERO_CREATE_BATCH_SIZE = 50
DEFAULT_RAINDROP_CREATE_BATCH_SIZE = 100
DEFAULT_ZOTERO_MIN_INTERVAL_SECONDS = 0.25
DEFAULT_RAINDROP_MIN_INTERVAL_SECONDS = 0.6

LAST_REQUEST_AT: dict[str, float] = {}


def zotero_user_id() -> str:
    user_id = os.getenv("ZOTERO_USER_ID")

    if not user_id:
        raise RuntimeError("Missing ZOTERO_USER_ID")

    return user_id


def zotero_api_prefix() -> str:
    return f"https://api.zotero.org/users/{zotero_user_id()}"


def zotero_headers(
    *,
    content_type: bool = False,
    if_unmodified_since_version: int | None = None,
    write_token: str | None = None,
) -> dict[str, str]:
    api_key = os.getenv("ZOTERO_API_KEY")

    if not api_key:
        raise RuntimeError("Missing ZOTERO_API_KEY")

    headers = {
        "Zotero-API-Key": api_key,
        "Zotero-API-Version": "3",
    }

    if content_type:
        headers["Content-Type"] = "application/json"

    if if_unmodified_since_version is not None:
        headers["If-Unmodified-Since-Version"] = str(if_unmodified_since_version)

    if write_token:
        headers["Zotero-Write-Token"] = write_token

    return headers


def raindrop_headers(*, content_type: bool = False) -> dict[str, str]:
    token = os.getenv("RAINDROP_TOKEN")

    if not token:
        raise RuntimeError("Missing RAINDROP_TOKEN")

    headers = {
        "Authorization": f"Bearer {token}",
    }

    if content_type:
        headers["Content-Type"] = "application/json"

    return headers


def bounded_int_from_env(
    env_name: str,
    default: int,
    *,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    raw = os.getenv(env_name)

    if raw is None or not str(raw).strip():
        value = default
    else:
        value = int(raw)

    if value < minimum:
        value = minimum

    if maximum is not None and value > maximum:
        value = maximum

    return value


def float_from_env(env_name: str, default: float) -> float:
    raw = os.getenv(env_name)

    if raw is None or not str(raw).strip():
        return default

    value = float(raw)
    return value if value >= 0 else 0.0


def zotero_create_batch_size() -> int:
    return bounded_int_from_env(
        "ZOTERO_CREATE_BATCH_SIZE",
        DEFAULT_ZOTERO_CREATE_BATCH_SIZE,
        maximum=50,
    )


def raindrop_create_batch_size() -> int:
    return bounded_int_from_env(
        "RAINDROP_CREATE_BATCH_SIZE",
        DEFAULT_RAINDROP_CREATE_BATCH_SIZE,
        maximum=100,
    )


def service_min_interval_seconds(service: str) -> float:
    if service == "zotero":
        return float_from_env("ZOTERO_MIN_INTERVAL_SECONDS", DEFAULT_ZOTERO_MIN_INTERVAL_SECONDS)

    if service == "raindrop":
        return float_from_env("RAINDROP_MIN_INTERVAL_SECONDS", DEFAULT_RAINDROP_MIN_INTERVAL_SECONDS)

    return 0.0


def wait_for_service_slot(service: str) -> None:
    minimum_interval = service_min_interval_seconds(service)

    if minimum_interval <= 0:
        return

    last_request_at = LAST_REQUEST_AT.get(service)
    if last_request_at is None:
        return

    elapsed = time.monotonic() - last_request_at
    remaining = minimum_interval - elapsed

    if remaining > 0:
        time.sleep(remaining)


def record_service_request(service: str) -> None:
    LAST_REQUEST_AT[service] = time.monotonic()


def honor_backoff(response: requests.Response) -> None:
    backoff = response.headers.get("Backoff")

    if not backoff:
        return

    try:
        seconds = float(backoff)
    except ValueError:
        return

    if seconds > 0:
        time.sleep(seconds)


def request_with_retry(
    method: str,
    url: str,
    *,
    service: str,
    headers: dict[str, str],
    params: dict[str, Any] | None = None,
    payload: Any = None,
    timeout: int = 30,
) -> requests.Response:
    while True:
        wait_for_service_slot(service)
        response = requests.request(
            method,
            url,
            headers=headers,
            params=params,
            json=payload,
            timeout=timeout,
        )
        record_service_request(service)

        if response.status_code == 429:
            retry_after = int(response.headers.get("Retry-After", "30"))
            time.sleep(retry_after)
            continue

        response.raise_for_status()
        honor_backoff(response)
        return response


def unique_preserving_order(values: list[str]) -> list[str]:
    seen = set()
    unique = []

    for value in values:
        if value in seen:
            continue

        unique.append(value)
        seen.add(value)

    return unique


def extract_raindrop_item(payload: dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload.get("item"), dict):
        return payload["item"]

    if isinstance(payload.get("result"), dict):
        return payload["result"]

    if "_id" in payload:
        return payload

    raise RuntimeError(f"Unexpected Raindrop response: {payload}")


def extract_raindrop_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = payload.get("items")

    if payload.get("result") is True and isinstance(items, list):
        return items

    raise RuntimeError(f"Unexpected Raindrop batch response: {payload}")


def fetch_zotero_item_data(item_key: str) -> dict[str, Any]:
    response = request_with_retry(
        "GET",
        f"{zotero_api_prefix()}/items/{item_key}",
        service="zotero",
        headers=zotero_headers(),
        params={"format": "json"},
    )
    payload = response.json()

    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]

    raise RuntimeError(f"Unexpected Zotero item response for {item_key}: {payload}")


def fetch_raindrop_item(item_id: str) -> dict[str, Any]:
    response = request_with_retry(
        "GET",
        f"https://api.raindrop.io/rest/v1/raindrop/{item_id}",
        service="raindrop",
        headers=raindrop_headers(),
    )

    return extract_raindrop_item(response.json())


def zotero_tag_records_from_names(names: list[str]) -> list[dict[str, str]]:
    return [{"tag": name} for name in names]


def merge_zotero_tags(existing: list[dict[str, Any]], additional: list[str]) -> list[dict[str, Any]]:
    merged = []
    seen = set()

    for record in existing:
        tag = str(record.get("tag", "")).strip()

        if not tag or tag in seen:
            continue

        merged.append({
            "tag": tag,
            "type": record.get("type"),
        })
        seen.add(tag)

    for tag in additional:
        tag_name = str(tag).strip()

        if not tag_name or tag_name in seen:
            continue

        merged.append({"tag": tag_name})
        seen.add(tag_name)

    return merged


def chunked(values: list[dict[str, Any]], size: int) -> list[list[dict[str, Any]]]:
    return [
        values[index:index + size]
        for index in range(0, len(values), size)
    ]


def batch_count(total_items: int, batch_size: int) -> int:
    if total_items <= 0:
        return 0

    return math.ceil(total_items / batch_size)


def base_result(action_name: str, action: dict[str, Any]) -> dict[str, Any]:
    return {
        "action": action_name,
        "title": action.get("title"),
        "id": action.get("id") or action.get("source_id"),
        "fingerprint": action.get("fingerprint"),
    }


def zotero_create_payload(action: dict[str, Any]) -> dict[str, Any]:
    collection_keys = action.get("proposed_collection_keys")

    if not collection_keys:
        single_key = action.get("proposed_collection_key")
        collection_keys = [single_key] if single_key else []

    item = {
        "itemType": action.get("proposed_zotero_item_type", "webpage"),
        "title": action.get("title") or action.get("url") or "Untitled",
        "url": action.get("url"),
        "tags": zotero_tag_records_from_names(action.get("proposed_tags", [])),
        "collections": collection_keys,
    }

    proposed_date = action.get("proposed_date")
    if proposed_date:
        item["date"] = proposed_date

    return item


def raindrop_create_payload(action: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "link": action.get("url"),
        "title": action.get("title") or action.get("url") or "Untitled",
        "tags": action.get("proposed_tags", []),
    }

    collection_id = action.get("proposed_collection_id")
    if collection_id not in (None, "", False):
        payload["collection"] = {"$id": int(collection_id)}

    return payload


def tag_fixurl_in_zotero(action: dict[str, Any]) -> dict[str, Any]:
    data = fetch_zotero_item_data(action["id"])
    current_tags = data.get("tags", [])
    merged_tags = merge_zotero_tags(current_tags, [FIX_URL_TAG])

    if any(str(tag.get("tag", "")).strip() == FIX_URL_TAG for tag in current_tags):
        return {"status": "skipped", "reason": "Tag already present"}

    request_with_retry(
        "PATCH",
        f"{zotero_api_prefix()}/items/{action['id']}",
        service="zotero",
        headers=zotero_headers(
            content_type=True,
            if_unmodified_since_version=int(data["version"]),
        ),
        payload={"tags": merged_tags},
    )

    return {"status": "success", "updated_key": action["id"]}


def tag_fixurl_in_raindrop(action: dict[str, Any]) -> dict[str, Any]:
    item = fetch_raindrop_item(action["id"])
    current_tags = unique_preserving_order(item.get("tags", []) or [])

    if FIX_URL_TAG in current_tags:
        return {"status": "skipped", "reason": "Tag already present"}

    merged_tags = unique_preserving_order(current_tags + [FIX_URL_TAG])
    request_with_retry(
        "PUT",
        f"https://api.raindrop.io/rest/v1/raindrop/{action['id']}",
        service="raindrop",
        headers=raindrop_headers(content_type=True),
        payload={"tags": merged_tags},
    )

    return {"status": "success", "updated_id": action["id"]}


ACTION_HANDLERS = {
    "tag_fixurl_in_zotero": tag_fixurl_in_zotero,
    "tag_fixurl_in_raindrop": tag_fixurl_in_raindrop,
}


def execute_zotero_create_batches(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []

    for batch in chunked(actions, zotero_create_batch_size()):
        payload = [zotero_create_payload(action) for action in batch]

        try:
            response = request_with_retry(
                "POST",
                f"{zotero_api_prefix()}/items",
                service="zotero",
                headers=zotero_headers(
                    content_type=True,
                    write_token=uuid.uuid4().hex,
                ),
                payload=payload,
            )
            response_payload = response.json()
        except Exception as exc:
            for action in batch:
                result = base_result("create_in_zotero", action)
                result["status"] = "failed"
                result["error"] = str(exc)
                results.append(result)
            continue

        success = response_payload.get("success", {})
        unchanged = response_payload.get("unchanged", {})
        failed = response_payload.get("failed", {})

        for index, action in enumerate(batch):
            result = base_result("create_in_zotero", action)
            index_key = str(index)

            if index_key in success:
                result["status"] = "success"
                result["created_key"] = success[index_key]
            elif index_key in unchanged:
                result["status"] = "skipped"
                result["reason"] = str(unchanged[index_key])
            elif index_key in failed:
                result["status"] = "failed"
                result["error"] = str(failed[index_key])
            else:
                result["status"] = "failed"
                result["error"] = f"Missing Zotero batch result entry for index {index_key}"

            results.append(result)

    return results


def execute_raindrop_create_batches(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []

    for batch in chunked(actions, raindrop_create_batch_size()):
        payload = {
            "items": [raindrop_create_payload(action) for action in batch],
        }

        try:
            response = request_with_retry(
                "POST",
                "https://api.raindrop.io/rest/v1/raindrops",
                service="raindrop",
                headers=raindrop_headers(content_type=True),
                payload=payload,
            )
            created_items = extract_raindrop_items(response.json())
        except Exception as exc:
            for action in batch:
                result = base_result("create_in_raindrop", action)
                result["status"] = "failed"
                result["error"] = str(exc)
                results.append(result)
            continue

        if len(created_items) != len(batch):
            error = (
                "Unexpected Raindrop batch response size: "
                f"expected {len(batch)}, got {len(created_items)}"
            )
            for action in batch:
                result = base_result("create_in_raindrop", action)
                result["status"] = "failed"
                result["error"] = error
                results.append(result)
            continue

        for action, item in zip(batch, created_items):
            result = base_result("create_in_raindrop", action)
            result["status"] = "success"
            result["created_id"] = str(item.get("_id") or item.get("id"))
            results.append(result)

    return results


def execute_individual_actions(
    action_name: str,
    actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    results = []
    handler = ACTION_HANDLERS[action_name]

    for action in actions:
        result = base_result(action_name, action)

        try:
            result.update(handler(action))
        except Exception as exc:
            result["status"] = "failed"
            result["error"] = str(exc)

        results.append(result)

    return results


def execute_plan(plan: dict[str, Any]) -> dict[str, Any]:
    results = []
    create_in_zotero_actions = plan["actions"]["create_in_zotero"]
    create_in_raindrop_actions = plan["actions"]["create_in_raindrop"]
    tag_fixurl_in_zotero_actions = plan["actions"]["tag_fixurl_in_zotero"]
    tag_fixurl_in_raindrop_actions = plan["actions"]["tag_fixurl_in_raindrop"]

    results.extend(execute_zotero_create_batches(create_in_zotero_actions))
    results.extend(execute_raindrop_create_batches(create_in_raindrop_actions))
    results.extend(execute_individual_actions("tag_fixurl_in_zotero", tag_fixurl_in_zotero_actions))
    results.extend(execute_individual_actions("tag_fixurl_in_raindrop", tag_fixurl_in_raindrop_actions))

    succeeded = sum(1 for result in results if result["status"] == "success")
    skipped = sum(1 for result in results if result["status"] == "skipped")
    failed = sum(1 for result in results if result["status"] == "failed")

    return {
        "summary": {
            **plan["summary"],
            "attempted_actions": len(results),
            "create_in_zotero_batches": batch_count(
                len(create_in_zotero_actions),
                zotero_create_batch_size(),
            ),
            "create_in_raindrop_batches": batch_count(
                len(create_in_raindrop_actions),
                raindrop_create_batch_size(),
            ),
            "succeeded_actions": succeeded,
            "skipped_actions": skipped,
            "failed_actions": failed,
            "applied": True,
        },
        "results": results,
    }


def main() -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Synchronize Zotero and Raindrop.io from a shared sync plan."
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

    parser.add_argument(
        "--apply",
        action="store_true",
        help="Perform the writes instead of printing the shared plan report.",
    )

    args = parser.parse_args()

    if args.apply and args.from_files:
        print("sync.py cannot apply writes when --from-files is set.", file=sys.stderr)
        return 2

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

        if not args.apply:
            print(json.dumps(build_sync_report(plan), indent=2, ensure_ascii=False))
            return 0

        execution_report = execute_plan(plan)
        print(json.dumps(execution_report, indent=2, ensure_ascii=False))
        return 1 if execution_report["summary"]["failed_actions"] else 0

    except Exception as exc:
        print(f"Sync failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
