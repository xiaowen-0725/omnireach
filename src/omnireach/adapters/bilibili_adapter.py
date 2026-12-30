"""Bilibili adapter: `bili search --json` + public `api.bilibili.com` view/follower/top-comments enrichment."""
from __future__ import annotations

import concurrent.futures
from typing import Any

from omnireach.adapters.common import build_evidence_item, extract_json_payload, run_cli_json, sanitize_cli_query
from omnireach.hygiene import classify_comment
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem
from omnireach.runtime import AdapterResponse, ExecutionContext

BILI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": "https://www.bilibili.com/",
}


def _parse_duration_sec(raw_dur: Any) -> int | None:
    if raw_dur is None:
        return None
    if isinstance(raw_dur, int):
        return raw_dur
    s = str(raw_dur).strip()
    parts = s.split(":")
    if all(p.isdigit() for p in parts):
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    return None


def _enrich_single_bvid(bvid: str, fetch_comments: bool, ctx: ExecutionContext) -> dict[str, Any]:
    out: dict[str, Any] = {}
    code, text, _h, _ra = ctx.http.get(
        f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
        headers=BILI_HEADERS,
        timeout=5.0,
        use_etag=True,
    )
    if code != 200:
        return out
    parsed = extract_json_payload(text)
    if not isinstance(parsed, dict) or parsed.get("code") != 0 or not isinstance(parsed.get("data"), dict):
        return out
    vdata = parsed["data"]
    out["pubdate"] = vdata.get("pubdate")
    out["desc"] = vdata.get("desc")
    out["duration"] = vdata.get("duration")
    stat = vdata.get("stat") if isinstance(vdata.get("stat"), dict) else {}
    out["stat"] = stat
    owner = vdata.get("owner") if isinstance(vdata.get("owner"), dict) else {}
    mid = owner.get("mid")
    out["mid"] = mid
    out["owner_name"] = owner.get("name")
    aid = vdata.get("aid")

    if mid:
        c2, t2, _, _ = ctx.http.get(
            f"https://api.bilibili.com/x/relation/stat?vmid={mid}",
            headers=BILI_HEADERS,
            timeout=4.0,
            use_etag=True,
        )
        if c2 == 200:
            p2 = extract_json_payload(t2)
            if isinstance(p2, dict) and isinstance(p2.get("data"), dict):
                out["follower"] = p2["data"].get("follower")

    if fetch_comments and aid:
        c3, t3, _, _ = ctx.http.get(
            f"https://api.bilibili.com/x/v2/reply?type=1&oid={aid}&sort=1&ps=5",
            headers=BILI_HEADERS,
            timeout=4.0,
            use_etag=True,
        )
        if c3 == 200:
            p3 = extract_json_payload(t3)
            replies = ((p3 or {}).get("data") or {}).get("replies") if isinstance(p3, dict) else None
            if isinstance(replies, list):
                cmts = []
                for rp in replies[:5]:
                    if isinstance(rp, dict):
                        msg = (rp.get("content") or {}).get("message")
                        mem = (rp.get("member") or {}).get("uname")
                        if msg:
                            cmts.append(classify_comment(msg, likes=rp.get("like"), author=mem))
                out["comments"] = cmts
    return out


def run_bili_cli(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(20, int(route.params.get("limit") or 12))
    safe_q = sanitize_cli_query(route.compiled_query)
    if not safe_q:
        return AdapterResponse(explicitly_empty=True)
    cmd = [
        "bili",
        "search",
        safe_q,
        "--type",
        "video",
        "-n",
        str(limit),
        "--page",
        "1",
        "--json",
    ]
    code, raw, parsed = run_cli_json(cmd, timeout=18.0)
    if code != 0:
        low = raw.lower()
        if "412" in low or "rate" in low or "风控" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.RATE_LIMITED, error_detail=raw[:240])
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])

    rows: list[Any] = []
    if isinstance(parsed, dict) and isinstance(parsed.get("data"), list):
        rows = parsed["data"]
    elif isinstance(parsed, list):
        rows = parsed
    else:
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=False)

    if not rows:
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=True)

    # Enrich top K videos concurrently via public Bilibili view/stat/reply APIs for real pubdate & view/fan ratio
    enrich_cap = 3 if ctx.intent.depth == "quick" else 7
    target_rows = [r for r in rows[:limit] if isinstance(r, dict) and r.get("bvid")]
    enrich_map: dict[str, dict[str, Any]] = {}
    to_enrich = target_rows[:enrich_cap]
    if to_enrich:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(to_enrich))) as pool:
            futs = {
                pool.submit(_enrich_single_bvid, str(r["bvid"]), idx < 2 and ctx.intent.depth != "quick", ctx): str(r["bvid"])
                for idx, r in enumerate(to_enrich)
            }
            for fut in concurrent.futures.as_completed(futs, timeout=8.0):
                bv = futs[fut]
                try:
                    enrich_map[bv] = fut.result()
                except Exception:
                    enrich_map[bv] = {}

    # Note: un-enriched tail items lack `pubdate` from `bili search`; only keep enriched items when strict time window is active
    has_strict_window = bool(ctx.intent.constraints.published_within and ctx.intent.constraints.published_within != "all")
    candidate_rows = to_enrich if (has_strict_window and enrich_map) else target_rows

    items: list[EvidenceItem] = []
    for r in candidate_rows:
        bvid = str(r.get("bvid") or "")
        info = enrich_map.get(bvid) or {}
        stat = info.get("stat") or {}
        url = f"https://www.bilibili.com/video/{bvid}"
        author_name = str(info.get("owner_name") or r.get("author") or "")
        mid = info.get("mid") or r.get("mid")
        ev = build_evidence_item(
            platform="bilibili",
            url=url,
            title=str(r.get("title") or ""),
            excerpt=str(info.get("desc") or r.get("description") or ""),
            native_id=bvid,
            author_id=str(mid) if mid else None,
            author_name=author_name or None,
            author_followers=info.get("follower"),
            published_at=info.get("pubdate") or r.get("pubdate"),
            language="zh",
            duration_sec=_parse_duration_sec(info.get("duration") or r.get("duration")),
            raw_metrics={
                "views": stat.get("view") if stat.get("view") is not None else r.get("play"),
                "likes": stat.get("like"),
                "saves": stat.get("favorite"),
                "comments": stat.get("reply") if stat.get("reply") is not None else r.get("review"),
                "shares": stat.get("share"),
            },
            evidence_grade=EvidenceGrade.PLATFORM_META,
        )
        if info.get("comments"):
            ev.top_comments.extend(info["comments"])
        items.append(ev)

    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(rows) == 0))
