"""YouTube adapters: zero-key `yt-dlp` weekly high-view search (`sp=CAMSAggD`), channel timeline, and OpenCLI bridge."""
from __future__ import annotations

import json
import subprocess
from typing import Any
from urllib.parse import quote_plus

from omnireach.adapters.common import build_evidence_item, run_cli_json, sanitize_cli_query
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem
from omnireach.runtime import AdapterResponse, ExecutionContext


def _normalize_yt_upload_date(raw: Any) -> str | None:
    if not raw:
        return None
    s = str(raw).strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}T00:00:00Z"
    return s


def parse_ytdlp_ndjson(raw_stdout: str) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    for line in raw_stdout.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        vid = str(obj.get("id") or "")
        title = str(obj.get("title") or "")
        if not vid or not title:
            continue
        url = str(obj.get("url") or obj.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}")
        if not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid}"
        ch_name = obj.get("channel") or obj.get("uploader")
        ch_id = obj.get("channel_id") or obj.get("uploader_id") or ch_name
        pub = _normalize_yt_upload_date(obj.get("upload_date")) or obj.get("timestamp")
        items.append(
            build_evidence_item(
                platform="youtube",
                url=url,
                title=title,
                excerpt=str(obj.get("description") or "")[:400],
                native_id=vid,
                author_id=str(ch_id) if ch_id else None,
                author_name=str(ch_name) if ch_name else None,
                author_handle=str(obj.get("uploader_id") or ch_id or "") or None,
                author_followers=obj.get("channel_follower_count"),
                published_at=pub,
                duration_sec=int(obj["duration"]) if isinstance(obj.get("duration"), (int, float)) else None,
                raw_metrics={
                    "views": obj.get("view_count"),
                    "likes": obj.get("like_count"),
                    "comments": obj.get("comment_count"),
                },
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return items


def run_yt_dlp(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(20, int(route.params.get("limit") or 10))
    sp = str(route.params.get("sp") or "CAMSAggD")
    q = route.compiled_query.strip()
    if not q:
        return AdapterResponse(explicitly_empty=True)
    search_url = f"https://www.youtube.com/results?search_query={quote_plus(q)}&sp={sp}"
    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        "--playlist-end",
        str(limit),
        search_url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=22.0, check=False)
    raw = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr and not proc.stdout else "")
    if proc.returncode != 0 and not proc.stdout.strip():
        low = raw.lower()
        if "429" in low or "too many requests" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.RATE_LIMITED, error_detail=raw[:240])
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])

    items = parse_ytdlp_ndjson(proc.stdout or "")
    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(items) == 0 and proc.returncode == 0))


def fetch_youtube_channel_videos(channel_handle: str, limit: int = 25) -> list[EvidenceItem]:
    """Fetch recent uploads from a YouTube handle (e.g. `@NateHerk` or full URL) for Watchlist monitoring."""
    target = channel_handle.strip()
    if not target.startswith("http"):
        handle = target if target.startswith("@") else f"@{target}"
        target = f"https://www.youtube.com/{handle}/videos"
    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        "--playlist-end",
        str(min(40, limit)),
        target,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=22.0, check=False)
    return parse_ytdlp_ndjson(proc.stdout or "")


def run_opencli_bridge_youtube(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(20, int(route.params.get("limit") or 10))
    code, raw, parsed = run_cli_json(["opencli", "youtube", "search", sanitize_cli_query(route.compiled_query), "-f", "json"], timeout=22.0)
    if code != 0:
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])
    rows = parsed.get("data") if isinstance(parsed, dict) and isinstance(parsed.get("data"), list) else (parsed if isinstance(parsed, list) else None)
    if rows is None:
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=False)
    items: list[EvidenceItem] = []
    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        vid = str(r.get("id") or r.get("videoId") or "")
        url = str(r.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else ""))
        title = str(r.get("title") or "")
        if not title and not url:
            continue
        items.append(
            build_evidence_item(
                platform="youtube",
                url=url,
                title=title,
                excerpt=str(r.get("description") or ""),
                native_id=vid or None,
                author_name=str(r.get("channel") or r.get("author") or "") or None,
                published_at=r.get("publishedAt") or r.get("published"),
                raw_metrics={"views": r.get("views") or r.get("viewCount")},
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(rows) == 0))
