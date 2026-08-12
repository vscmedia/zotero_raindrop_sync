#!/usr/bin/env python3

from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
import re

TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "ref",
    "ref_src",
}

TRACKING_PREFIXES = (
    "utm_",
)

SUSPICIOUS_URL_PATTERNS = [
    {
        "name": "elsevier_linkinghub",
        "contains": "linkinghub.elsevier.com/retrieve/pii/",
        "message": "Elsevier LinkingHub forwarding URL; consider replacing with the final ScienceDirect URL or DOI.",
    },
    {
        "name": "archive_is_snapshot",
        "contains": "archive.is/",
        "message": "Archive snapshot URL; consider whether the original URL should also be recorded.",
    },
    {
        "name": "archive_ph_snapshot",
        "contains": "archive.ph/",
        "message": "Archive snapshot URL; consider whether the original URL should also be recorded.",
    },
]


def url_warnings(raw_url: str | None) -> list[dict[str, str]]:
    if not raw_url:
        return []

    lowered = raw_url.lower()
    warnings = []

    for pattern in SUSPICIOUS_URL_PATTERNS:
        if pattern["contains"] in lowered:
            warnings.append({
                "code": pattern["name"],
                "message": pattern["message"],
            })

    return warnings


def needs_url_fix(raw_url: str | None) -> bool:
    return len(url_warnings(raw_url)) > 0

def canonical_url(raw_url: str | None) -> str | None:
    """
    Convert a URL into a conservative comparison key.

    This is intentionally cautious. It removes obvious tracking noise,
    but does not try to infer that different URLs are the same resource.
    """
    if not raw_url:
        return None

    raw_url = raw_url.strip()
    if not raw_url:
        return None

    # DOI special case.
    doi_match = re.search(r"(10\.\d{4,9}/[^\s]+)", raw_url, flags=re.I)
    if doi_match and ("doi.org" in raw_url.lower() or raw_url.lower().startswith("10.")):
        doi = doi_match.group(1).rstrip(").,;").lower()
        return f"doi:{doi}"

    if "://" not in raw_url:
        raw_url = "https://" + raw_url

    parsed = urlparse(raw_url)

    scheme = parsed.scheme.lower()
    host = parsed.netloc.lower()

    if host.startswith("www."):
        host = host[4:]

    path = parsed.path or ""
    if path != "/":
        path = path.rstrip("/")

    query_pairs = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        key_lower = key.lower()

        if key_lower in TRACKING_PARAMS:
            continue

        if any(key_lower.startswith(prefix) for prefix in TRACKING_PREFIXES):
            continue

        query_pairs.append((key, value))

    query = urlencode(sorted(query_pairs))

    return urlunparse((scheme, host, path, "", query, ""))
