"""Xiaohongshu adapter: OpenCLI Browser Bridge search + xsec_token preservation + author baseline & comment mining."""
from __future__ import annotations

import statistics
from typing import Any

from omnireach.adapters.common import build_evidence_item, run_cli_json, sanitize_cli_query
from omnireach.hygiene import classify_comment, inspect_raw_for_false_200, parse_metric_count
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem
from omnireach.runtime import AdapterResponse, ExecutionContext


def run_opencli_bridge_xhs(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(20, int(route.params.get("limit") or 15))
    cmd = ["opencli", "xiaohongshu", "search", sanitize_cli_query(route.compiled_query), "-f", "json"]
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
    seen_authors: list[str] = []

    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        nid = str(r.get("id") or r.get("note_id") or r.get("noteId") or "")
        title = str(r.get("title") or r.get("display_title") or r.get("desc") or "")
        desc = str(r.get("desc") or r.get("excerpt") or "")
        xsec = str(r.get("xsec_token") or r.get("xsecToken") or "")
        url = str(r.get("url") or (f"https://www.xiaohongshu.com/explore/{nid}" if nid else ""))
        if url and xsec and "xsec_token=" not in url:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}xsec_token={xsec}"

        user_obj = r.get("user") if isinstance(r.get("user"), dict) else {}
        uid = str(user_obj.get("user_id") or user_obj.get("id") or r.get("author_id") or r.get("userId") or "")
        uname = str(user_obj.get("nickname") or user_obj.get("name") or r.get("author") or r.get("nickname") or "")
        if uid and uid not in seen_authors:
            seen_authors.append(uid)

        ev = build_evidence_item(
            platform="xiaohongshu",
            url=url,
            title=title or desc[:80],
            excerpt=desc,
            native_id=nid or None,
            author_id=uid or None,
            author_name=uname or None,
            published_at=r.get("time") or r.get("published_at") or r.get("date"),
            language="zh",
            raw_metrics={
                "likes": r.get("likes") if r.get("likes") is not None else r.get("liked_count"),
                "saves": r.get("saves") if r.get("saves") is not None else r.get("collected_count"),
                "comments": r.get("comments") if r.get("comments") is not None else r.get("comment_count"),
                "shares": r.get("shares") if r.get("shares") is not None else r.get("share_count"),
            },
            evidence_grade=EvidenceGrade.PLATFORM_META,
        )
        # Attach inline comments if upstream payload included them
        if isinstance(r.get("top_comments"), list):
            for c in r["top_comments"][:4]:
                if isinstance(c, dict) and c.get("content"):
                    ev.top_comments.append(classify_comment(c["content"], likes=c.get("likes"), author=c.get("author")))
        items.append(ev)

    # Optional 30-note author baseline sampling for top 2 un-cached authors in thorough mode
    baselines: dict[str, tuple[float, int]] = {}
    if ctx.intent.depth == "thorough":
        for uid in seen_authors[:2]:
            if ctx.state.get_entity_baseline("xiaohongshu", uid) is not None:
                continue
            u_code, _u_raw, u_parsed = run_cli_json(["opencli", "xiaohongshu", "user", uid, "-f", "json"], timeout=12.0)
            if u_code == 0 and isinstance(u_parsed, dict):
                notes = u_parsed.get("notes") or (u_parsed.get("data") if isinstance(u_parsed.get("data"), list) else [])
                like_vals: list[int] = []
                for n in (notes or [])[:30]:
                    if isinstance(n, dict):
                        lv, _ = parse_metric_count(n.get("likes") or n.get("liked_count"))
                        if lv is not None:
                            like_vals.append(lv)
                if len(like_vals) >= 5:
                    baselines[f"xiaohongshu:{uid.lower()}"] = (float(statistics.median(like_vals)), len(like_vals))

    return AdapterResponse(
        raw_text=raw,
        items=items,
        explicitly_empty=(len(rows) == 0),
        discovered_baselines=baselines,
    )
