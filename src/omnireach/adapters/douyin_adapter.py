"""Douyin (抖音) adapter: OpenCLI Browser Bridge search + 64-bit Snowflake ID timestamp decoding."""
from __future__ import annotations

from typing import Any

from omnireach.adapters.common import build_evidence_item, run_cli_json, sanitize_cli_query
from omnireach.hygiene import decode_douyin_id_timestamp, inspect_raw_for_false_200
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem
from omnireach.runtime import AdapterResponse, ExecutionContext


def run_opencli_bridge_douyin(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(20, int(route.params.get("limit") or 15))
    cmd = ["opencli", "douyin", "search", sanitize_cli_query(route.compiled_query), "-f", "json"]
    code, raw, parsed = run_cli_json(cmd, timeout=24.0)

    gate_st, gate_msg = inspect_raw_for_false_200(raw)
    if gate_st:
        return AdapterResponse(raw_text=raw, error_status=gate_st, error_detail=gate_msg)

    if code != 0:
        low = raw.lower()
        if "login" in low or "登录" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.AUTH_REQUIRED, error_detail=raw[:240])
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])

    rows: list[Any] | None = None
    if isinstance(parsed, dict) and isinstance(parsed.get("data"), list):
        rows = parsed["data"]
    elif isinstance(parsed, list):
        rows = parsed
    if rows is None:
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=False)

    items: list[EvidenceItem] = []
    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        vid = str(r.get("aweme_id") or r.get("id") or r.get("video_id") or "")
        url = str(r.get("url") or (f"https://www.douyin.com/video/{vid}" if vid else ""))
        title = str(r.get("desc") or r.get("title") or "")
        if not title and not url:
            continue
        author_obj = r.get("author") if isinstance(r.get("author"), dict) else {}
        author_name = str(author_obj.get("nickname") or author_obj.get("name") or r.get("author") or "")
        author_id = str(author_obj.get("uid") or author_obj.get("sec_uid") or r.get("author_id") or "")
        # Recover exact creation time from 64-bit Snowflake aweme_id when search omits create_time!
        pub_raw = r.get("create_time") or r.get("published_at") or decode_douyin_id_timestamp(vid or url, now=ctx.now)
        stats = r.get("statistics") if isinstance(r.get("statistics"), dict) else r
        items.append(
            build_evidence_item(
                platform="douyin",
                url=url,
                title=title[:140],
                excerpt=title,
                native_id=vid or None,
                author_id=author_id or None,
                author_name=author_name or None,
                published_at=pub_raw,
                language="zh",
                raw_metrics={
                    "likes": stats.get("digg_count") if stats.get("digg_count") is not None else r.get("likes"),
                    "comments": stats.get("comment_count") if stats.get("comment_count") is not None else r.get("comments"),
                    "shares": stats.get("share_count") if stats.get("share_count") is not None else r.get("shares"),
                    "saves": stats.get("collect_count") if stats.get("collect_count") is not None else r.get("saves"),
                },
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(rows) == 0))
