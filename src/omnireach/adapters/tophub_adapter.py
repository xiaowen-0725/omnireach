"""Meta-aggregator hot-board adapters: 今日热榜 (Tophub OpenAPI) & DailyHot self-hosted mirror with aggregator_unwrap."""
from __future__ import annotations

import os
from typing import Any

from omnireach.adapters.common import build_evidence_item, extract_json_payload
from omnireach.hygiene import unwrap_aggregator_item
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem, Observation
from omnireach.runtime import AdapterResponse, ExecutionContext


def _unwrap_hot_rows(
    rows: list[dict[str, Any]],
    provider_id: str,
    board_label: str,
    filter_keyword: str,
    operation: str,
    limit: int,
) -> list[EvidenceItem]:
    q_tokens = [t.lower() for t in (filter_keyword or "").split() if len(t) >= 2]
    items: list[EvidenceItem] = []
    for idx, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or r.get("name") or "").strip()
        url = str(r.get("url") or r.get("mobileUrl") or r.get("link") or "").strip()
        excerpt = str(r.get("desc") or r.get("description") or r.get("excerpt") or "").strip()
        source_name = str(r.get("sitename") or r.get("source") or board_label or "").strip()
        hot_val = r.get("extra") or r.get("hot") or r.get("hotValue") or r.get("score")
        if not title:
            continue
        if operation != "hot_rankings" and q_tokens:
            hay = f"{title} {excerpt} {source_name}".lower()
            if not any(tok in hay for tok in q_tokens):
                continue
        ev = build_evidence_item(
            platform="tophub",
            url=url or f"https://tophub.today/item/{idx}",
            title=title,
            excerpt=excerpt,
            native_id=str(r.get("id") or f"{provider_id}_{idx}"),
            author_name=source_name or None,
            published_at=r.get("timestamp") or r.get("time") or r.get("published_at"),
            raw_metrics={"score": hot_val},
            evidence_grade=EvidenceGrade.RANKING_ENTRY,
        )
        ev.observations.append(
            Observation(
                source_provider=provider_id,
                kind="ranking",
                label=f"{source_name or board_label} #{idx}" + (f" ({hot_val})" if hot_val else ""),
                rank=idx,
                url=url or None,
            )
        )
        unwrap_aggregator_item(provider_id, ev, original_url=url, source_name=source_name)
        items.append(ev)
        if len(items) >= limit:
            break
    return items


def run_tophub_api(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    api_key = os.environ.get("TOPHUB_API_KEY", "").strip()
    if not api_key:
        return AdapterResponse(error_status=AttemptStatus.AUTH_REQUIRED, error_detail="Missing TOPHUB_API_KEY")
    limit = int(route.params.get("limit") or 15)
    operation = str(route.params.get("operation") or "hot_rankings")
    # Default flagship hot node (`mproPpoq6O` = 知乎热榜 / or `/nodes` overview)
    node_id = str(route.params.get("node_id") or "mproPpoq6O")
    url = f"https://api.tophubdata.com/nodes/{node_id}"
    code, text, _h, ra = ctx.http.get(
        url,
        headers={"Authorization": api_key},
        timeout=15.0,
        use_etag=True,
    )
    if code in (401, 403):
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.AUTH_REQUIRED, error_detail=f"Tophub HTTP {code}")
    if code == 429:
        return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail="Tophub 429")
    if code >= 500:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.TIMEOUT, error_detail=f"Tophub HTTP {code}")
    if code >= 400:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=f"Tophub HTTP {code}")

    data = extract_json_payload(text)
    node_data = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else {}
    rows = node_data.get("items") if isinstance(node_data.get("items"), list) else []
    board_name = str(node_data.get("name") or "今日热榜")
    items = _unwrap_hot_rows(
        rows=rows,
        provider_id="tophub_api",
        board_label=board_name,
        filter_keyword=str(route.params.get("filter_keyword") or route.compiled_query or ""),
        operation=operation,
        limit=limit,
    )
    return AdapterResponse(raw_text=text, items=items, explicitly_empty=(len(items) == 0))


def run_dailyhot(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    base_url = os.environ.get("DAILYHOT_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        return AdapterResponse(error_status=AttemptStatus.ENV_OFFLINE, error_detail="DAILYHOT_BASE_URL not configured")
    limit = int(route.params.get("limit") or 15)
    operation = str(route.params.get("operation") or "hot_rankings")
    board_path = "weibo" if route.platform == "weibo" else str(route.params.get("board") or "zhihu")
    url = f"{base_url}/{board_path}"
    code, text, _h, ra = ctx.http.get(url, timeout=12.0, use_etag=True)
    if code == 429:
        return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail="DailyHot 429")
    if code >= 500:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.TIMEOUT, error_detail=f"DailyHot HTTP {code}")
    if code >= 400:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=f"DailyHot HTTP {code}")

    data = extract_json_payload(text)
    rows = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else (data if isinstance(data, list) else [])
    board_title = str((data.get("title") if isinstance(data, dict) else None) or board_path)
    items = _unwrap_hot_rows(
        rows=rows,
        provider_id="dailyhot",
        board_label=board_title,
        filter_keyword=str(route.params.get("filter_keyword") or route.compiled_query or ""),
        operation=operation,
        limit=limit,
    )
    return AdapterResponse(raw_text=text, items=items, explicitly_empty=(len(items) == 0))
