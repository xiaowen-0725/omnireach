"""Phase 2 social & community adapters: V2EX public API, Reddit, Zhihu, Weibo, and Xiaoyuzhou (material rail)."""
from __future__ import annotations

from typing import Any

from omnireach.adapters.common import build_evidence_item, extract_json_payload, run_cli_json, sanitize_cli_query
from omnireach.hygiene import inspect_raw_for_false_200
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem, EvidenceRole, Observation
from omnireach.runtime import AdapterResponse, ExecutionContext


def run_v2ex_public(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(25, int(route.params.get("limit") or 15))
    operation = str(route.params.get("operation") or "search_content")
    q_tokens = [t.lower() for t in str(route.params.get("filter_keyword") or route.compiled_query or "").split() if len(t) >= 2]

    endpoints = ["hot.json", "latest.json"] if operation != "hot_rankings" else ["hot.json"]
    seen_ids: set[str] = set()
    items: list[EvidenceItem] = []
    raw_chunks: list[str] = []

    for ep in endpoints:
        code, text, _h, ra = ctx.http.get(f"https://www.v2ex.com/api/topics/{ep}", timeout=12.0, use_etag=True)
        raw_chunks.append(text)
        if code == 429:
            return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail="V2EX 429")
        if code >= 500:
            return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.TIMEOUT, error_detail=f"V2EX HTTP {code}")
        if code >= 400:
            continue
        rows = extract_json_payload(text)
        if not isinstance(rows, list):
            continue
        for rank_idx, r in enumerate(rows, start=1):
            if not isinstance(r, dict):
                continue
            tid = str(r.get("id") or "")
            if not tid or tid in seen_ids:
                continue
            title = str(r.get("title") or "")
            content = str(r.get("content") or "")
            node_title = str((r.get("node") or {}).get("title") or "") if isinstance(r.get("node"), dict) else ""
            if operation != "hot_rankings" and q_tokens:
                hay = f"{title} {content} {node_title}".lower()
                if not any(tok in hay for tok in q_tokens):
                    continue
            seen_ids.add(tid)
            member = r.get("member") if isinstance(r.get("member"), dict) else {}
            url = str(r.get("url") or f"https://www.v2ex.com/t/{tid}")
            ev = build_evidence_item(
                platform="v2ex",
                url=url,
                title=title,
                excerpt=content[:360] or f"[{node_title}]",
                native_id=tid,
                author_handle=str(member.get("username") or "") or None,
                author_name=str(member.get("username") or "") or None,
                published_at=r.get("created"),
                language="zh",
                raw_metrics={"comments": r.get("replies")},
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
            if ep == "hot.json":
                ev.observations.append(
                    Observation(
                        source_provider="v2ex_public",
                        kind="ranking",
                        label=f"V2EX Hot #{rank_idx} ({node_title})",
                        rank=rank_idx,
                        url=url,
                    )
                )
            items.append(ev)
            if len(items) >= limit:
                break
        if len(items) >= limit:
            break

    combined = "\n".join(raw_chunks)
    return AdapterResponse(raw_text=combined, items=items, explicitly_empty=(len(items) == 0))


def _generic_opencli_social(
    cmd: list[str],
    platform: str,
    limit: int,
    filter_keyword: str = "",
    operation: str = "search_content",
    default_role: str = EvidenceRole.DISCOVERY,
    obs_label_prefix: str | None = None,
) -> AdapterResponse:
    code, raw, parsed = run_cli_json(cmd, timeout=22.0)
    gate_st, gate_msg = inspect_raw_for_false_200(raw)
    if gate_st:
        return AdapterResponse(raw_text=raw, error_status=gate_st, error_detail=gate_msg)
    if code != 0:
        low = raw.lower()
        if "login" in low or "auth" in low or "登录" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.AUTH_REQUIRED, error_detail=raw[:240])
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])

    rows: list[Any] | None = None
    if isinstance(parsed, dict) and isinstance(parsed.get("data"), list):
        rows = parsed["data"]
    elif isinstance(parsed, list):
        rows = parsed
    if rows is None:
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=False)

    q_tokens = [t.lower() for t in (filter_keyword or "").split() if len(t) >= 2]
    items: list[EvidenceItem] = []
    for idx, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or r.get("name") or r.get("text") or r.get("content") or "").strip()
        excerpt = str(r.get("excerpt") or r.get("description") or r.get("selftext") or r.get("summary") or r.get("text") or "").strip()
        url = str(r.get("url") or r.get("permalink") or r.get("link") or "").strip()
        if url.startswith("/r/"):
            url = f"https://www.reddit.com{url}"
        if not title and not url:
            continue
        if operation != "hot_rankings" and q_tokens:
            if not any(tok in f"{title} {excerpt}".lower() for tok in q_tokens):
                continue
        author = r.get("author") or r.get("user") or r.get("podcast")
        if isinstance(author, dict):
            author = author.get("name") or author.get("screen_name") or author.get("nickname")
        ev = build_evidence_item(
            platform=platform,
            url=url or f"https://{platform}.local/item/{idx}",
            title=title[:180],
            excerpt=excerpt[:400],
            native_id=str(r.get("id") or r.get("eid") or idx),
            author_name=str(author) if author else None,
            published_at=r.get("created_at") or r.get("created_utc") or r.get("time") or r.get("published_at") or r.get("pubDate"),
            raw_metrics={
                "score": r.get("score") or r.get("upvotes") or r.get("hot"),
                "likes": r.get("likes") or r.get("voteup_count") or r.get("attitudes_count"),
                "comments": r.get("comments") or r.get("num_comments") or r.get("comment_count") or r.get("replies"),
                "shares": r.get("reposts_count") or r.get("shares"),
            },
            evidence_grade=EvidenceGrade.RANKING_ENTRY if obs_label_prefix else EvidenceGrade.PLATFORM_META,
            evidence_role=default_role,
        )
        if obs_label_prefix:
            ev.observations.append(
                Observation(
                    source_provider=f"opencli:{platform}",
                    kind="ranking",
                    label=f"{obs_label_prefix} #{idx}",
                    rank=idx,
                    url=ev.canonical_url,
                )
            )
        items.append(ev)
        if len(items) >= limit:
            break
    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(rows) == 0 or len(items) == 0))


def run_opencli_public_v2ex(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    return _generic_opencli_social(
        ["opencli", "v2ex", "hot", "-f", "json"],
        platform="v2ex",
        limit=int(route.params.get("limit") or 15),
        filter_keyword=str(route.params.get("filter_keyword") or route.compiled_query or ""),
        operation=str(route.params.get("operation") or "search_content"),
        obs_label_prefix="V2EX Hot",
    )


def run_opencli_public_reddit(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    return _generic_opencli_social(
        ["opencli", "reddit", "hot", "-f", "json"],
        platform="reddit",
        limit=int(route.params.get("limit") or 15),
        filter_keyword=route.compiled_query,
        operation=str(route.params.get("operation") or "search_content"),
        obs_label_prefix="Reddit Hot",
    )


def run_opencli_bridge_reddit(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    return _generic_opencli_social(
        ["opencli", "reddit", "search", sanitize_cli_query(route.compiled_query), "-f", "json"],
        platform="reddit",
        limit=int(route.params.get("limit") or 15),
    )


def run_opencli_bridge_zhihu(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    op = str(route.params.get("operation") or "search_content")
    safe_q = sanitize_cli_query(route.compiled_query)
    cmd = ["opencli", "zhihu", "hot", "-f", "json"] if op == "hot_rankings" else ["opencli", "zhihu", "search", safe_q, "-f", "json"]
    return _generic_opencli_social(
        cmd,
        platform="zhihu",
        limit=int(route.params.get("limit") or 15),
        filter_keyword="" if op == "hot_rankings" else safe_q,
        operation=op,
        obs_label_prefix="知乎热榜" if op == "hot_rankings" else None,
    )


def run_opencli_bridge_weibo(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    op = str(route.params.get("operation") or "search_content")
    safe_q = sanitize_cli_query(route.compiled_query)
    cmd = ["opencli", "weibo", "hot", "-f", "json"] if (op == "hot_rankings" or route.endpoint_id == "weibo_hot") else ["opencli", "weibo", "search", safe_q, "-f", "json"]
    return _generic_opencli_social(
        cmd,
        platform="weibo",
        limit=int(route.params.get("limit") or 15),
        filter_keyword="" if op == "hot_rankings" else safe_q,
        operation=op,
        obs_label_prefix="微博热搜" if op == "hot_rankings" else None,
    )


def run_opencli_bridge_xiaoyuzhou(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    return _generic_opencli_social(
        ["opencli", "xiaoyuzhou", "podcast", sanitize_cli_query(route.compiled_query), "-f", "json"],
        platform="xiaoyuzhou",
        limit=int(route.params.get("limit") or 10),
        default_role=EvidenceRole.MATERIAL,
    )
