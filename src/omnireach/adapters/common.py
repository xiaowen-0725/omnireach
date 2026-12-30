"""Shared subprocess JSON extraction and normalized EvidenceItem construction helpers."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from typing import Any


def sanitize_cli_query(raw_query: str) -> str:
    """Prevent subprocess argument/flag injection when passing untrusted queries to local CLIs."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw_query or "")).strip()
    if not cleaned:
        return ""
    # Strip leading dashes from the query string so CLIs never interpret it as an option flag
    cleaned = cleaned.lstrip("-").strip()
    # Also neutralize any `--flag` tokens inside positional queries
    tokens = [tok.lstrip("-") if tok.startswith("--") else tok for tok in cleaned.split()]
    return " ".join(t for t in tokens if t).strip()

from omnireach.hygiene import (
    canonicalize_url,
    clean_text,
    extract_origin_id,
    infer_platform_from_url,
    normalize_timestamp,
    parse_metric_count,
)
from omnireach.models import EvidenceGrade, EvidenceItem, EvidenceRole


def extract_json_payload(raw_output: str) -> Any | None:
    """Extract first valid JSON object or array from CLI stdout (ignoring leading spinner/warning text)."""
    if not raw_output:
        return None
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(raw_output):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(raw_output[idx:])
                return obj
            except json.JSONDecodeError:
                continue
    return None


def run_cli_json(cmd: list[str], timeout: float = 18.0) -> tuple[int, str, Any | None]:
    """Run local CLI subprocess safely without shell=True and decode JSON payload."""
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr and not proc.stdout else "")
    parsed = extract_json_payload(proc.stdout or "")
    return proc.returncode, combined, parsed


def build_evidence_item(
    *,
    platform: str,
    url: str,
    title: str,
    excerpt: str = "",
    body: str | None = None,
    native_id: str | None = None,
    author_id: str | None = None,
    author_name: str | None = None,
    author_handle: str | None = None,
    author_followers: Any = None,
    published_at: Any = None,
    discovered_at: Any = None,
    language: str | None = None,
    duration_sec: int | None = None,
    raw_metrics: dict[str, Any] | None = None,
    evidence_grade: str = EvidenceGrade.PLATFORM_META,
    evidence_role: str = EvidenceRole.DISCOVERY,
    infer_platform: bool = False,
) -> EvidenceItem:
    canon_url, fetch_url = canonicalize_url(url)
    true_plat = infer_platform_from_url(canon_url, fallback=platform) if infer_platform else platform
    origin_id = extract_origin_id(true_plat, canon_url, native_id)
    item_seed = origin_id or canon_url or f"{true_plat}:{title}"
    item_id = native_id or hashlib.sha1(item_seed.encode("utf-8")).hexdigest()[:16]

    followers_val, approx_f = parse_metric_count(author_followers)
    approx_any = approx_f

    metrics: dict[str, int | None] = {
        "likes": None,
        "comments": None,
        "shares": None,
        "saves": None,
        "views": None,
        "reads": None,
        "stars": None,
        "forks": None,
        "score": None,
    }
    if raw_metrics:
        for k, raw_v in raw_metrics.items():
            if k in metrics:
                val, is_approx = parse_metric_count(raw_v)
                metrics[k] = val
                approx_any = approx_any or is_approx

    actor_raw = author_handle or author_id or author_name
    actor_id = f"{true_plat}:{str(actor_raw).strip().lower()}" if actor_raw else ""

    return EvidenceItem(
        item_id=str(item_id),
        canonical_url=canon_url,
        fetch_url=fetch_url,
        platform=true_plat,
        title=clean_text(title, max_len=240),
        excerpt=clean_text(excerpt, max_len=500),
        body=clean_text(body, max_len=2400) if body else None,
        origin_id=origin_id,
        actor_id=actor_id,
        evidence_role=evidence_role,
        evidence_grade=evidence_grade,
        author={
            "id": str(author_id) if author_id is not None else None,
            "name": clean_text(author_name, max_len=80) if author_name else None,
            "handle": str(author_handle) if author_handle else None,
            "followers": followers_val,
        },
        published_at=normalize_timestamp(published_at),
        discovered_at=normalize_timestamp(discovered_at),
        language=language,
        duration_sec=duration_sec,
        metrics=metrics,
        approx_metrics=approx_any,
    )
