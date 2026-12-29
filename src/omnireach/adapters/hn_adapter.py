"""Hacker News adapters: Algolia time-bounded JSON API + `opencli hackernews` frontpage ranking scan."""
from __future__ import annotations

from urllib.parse import urlencode

from omnireach.adapters.common import build_evidence_item, extract_json_payload, run_cli_json
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem, Observation
from omnireach.runtime import AdapterResponse, ExecutionContext


def run_hn_algolia(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(30, int(route.params.get("limit") or 15))
    operation = route.params.get("operation") or "search_content"
    endpoint = str(route.params.get("endpoint") or "search")

    if operation == "hot_rankings" or not route.compiled_query.strip():
        qs = urlencode({"tags": "front_page", "hitsPerPage": limit})
        url = f"https://hn.algolia.com/api/v1/search?{qs}"
    else:
        q_params = {
            "query": route.compiled_query,
            "tags": "story",
            "hitsPerPage": limit,
        }
        if route.params.get("numericFilters"):
            q_params["numericFilters"] = str(route.params["numericFilters"])
        url = f"https://hn.algolia.com/api/v1/{endpoint}?{urlencode(q_params)}"

    code, text, _h, ra = ctx.http.get(url, timeout=15.0, use_etag=True)
    if code == 429:
        return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail="HN Algolia 429")
    if code >= 500:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.TIMEOUT, error_detail=f"HN Algolia transient HTTP {code}")
    if code >= 400:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=f"HN Algolia HTTP {code}")

    data = extract_json_payload(text)
    if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
        return AdapterResponse(raw_text=text, items=[], explicitly_empty=False)

    hits = data["hits"]
    items: list[EvidenceItem] = []
    for idx, h in enumerate(hits, start=1):
        if not isinstance(h, dict):
            continue
        oid = str(h.get("objectID") or "")
        title = str(h.get("title") or h.get("story_title") or "")
        if not oid or not title:
            continue
        hn_url = f"https://news.ycombinator.com/item?id={oid}"
        ext_url = str(h.get("url") or "")
        story_txt = str(h.get("story_text") or "")
        excerpt = f"[External: {ext_url}] {story_txt}".strip() if ext_url else story_txt
        ev = build_evidence_item(
            platform="hn",
            url=hn_url,
            title=title,
            excerpt=excerpt,
            native_id=oid,
            author_handle=str(h.get("author") or "") or None,
            author_name=str(h.get("author") or "") or None,
            published_at=h.get("created_at") or h.get("created_at_i"),
            language="en",
            raw_metrics={
                "score": h.get("points"),
                "comments": h.get("num_comments"),
            },
            evidence_grade=EvidenceGrade.PLATFORM_META,
        )
        if operation == "hot_rankings":
            ev.observations.append(
                Observation(
                    source_provider="hn_algolia:front_page",
                    kind="ranking",
                    label=f"HN Front Page #{idx} ({h.get('points', 0)} pts)",
                    rank=idx,
                    score=float(h["points"]) if isinstance(h.get("points"), (int, float)) else None,
                    url=hn_url,
                )
            )
        items.append(ev)

    return AdapterResponse(raw_text=text, items=items, explicitly_empty=(len(hits) == 0))


def run_opencli_public_hn(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = int(route.params.get("limit") or 15)
    operation = route.params.get("operation") or "search_content"
    code, raw, parsed = run_cli_json(["opencli", "hackernews", "top", "-f", "json"], timeout=15.0)
    if code != 0 or not isinstance(parsed, dict):
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:200])

    rows = parsed.get("data") if isinstance(parsed.get("data"), list) else []
    filter_kw = str(route.params.get("filter_keyword") or route.compiled_query or "").strip().lower()
    tokens = [t for t in filter_kw.split() if len(t) >= 2]

    items: list[EvidenceItem] = []
    for idx, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            continue
        oid = str(r.get("id") or idx)
        title = str(r.get("title") or "")
        if not title:
            continue
        if operation != "hot_rankings" and tokens:
            if not any(tok in title.lower() for tok in tokens):
                continue
        hn_url = f"https://news.ycombinator.com/item?id={oid}" if oid.isdigit() else str(r.get("url") or "")
        ev = build_evidence_item(
            platform="hn",
            url=hn_url,
            title=title,
            excerpt=str(r.get("url") or ""),
            native_id=oid,
            author_handle=str(r.get("by") or r.get("author") or "") or None,
            published_at=r.get("time") or r.get("created_at"),
            language="en",
            raw_metrics={
                "score": r.get("score") or r.get("points"),
                "comments": r.get("descendants") or r.get("comments"),
            },
            evidence_grade=EvidenceGrade.RANKING_ENTRY,
        )
        ev.observations.append(
            Observation(
                source_provider="opencli_public:hackernews",
                kind="ranking",
                label=f"HN Top #{idx}",
                rank=idx,
                url=hn_url,
            )
        )
        items.append(ev)
        if len(items) >= limit:
            break

    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(rows) == 0 or len(items) == 0))
