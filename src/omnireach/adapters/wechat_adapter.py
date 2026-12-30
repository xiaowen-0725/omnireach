"""WeChat MP (公众号) adapter: OpenCLI Sogou Weixin + optional WECHAT_RSS_URLS + strict reads=None hygiene."""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from typing import Any

from omnireach.adapters.common import build_evidence_item, run_cli_json, sanitize_cli_query
from omnireach.hygiene import inspect_raw_for_false_200
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem
from omnireach.runtime import AdapterResponse, ExecutionContext


def _scan_optional_wechat_rss(route: CompiledRoute, ctx: ExecutionContext) -> list[EvidenceItem]:
    rss_env = os.environ.get("WECHAT_RSS_URLS", "").strip()
    if not rss_env:
        return []
    q_tokens = [t.lower() for t in (route.compiled_query or "").split() if len(t) >= 2]
    out: list[EvidenceItem] = []
    for feed_url in [u.strip() for u in rss_env.split(",") if u.strip()][:5]:
        try:
            code, xml_text, _h, _ra = ctx.http.get(feed_url, timeout=8.0, use_etag=True)
            if code != 200:
                continue
            root = ET.fromstring(xml_text)
            for elem in root.findall(".//item")[:20]:
                title = (elem.findtext("title") or "").strip()
                link = (elem.findtext("link") or "").strip()
                desc = (elem.findtext("description") or "").strip()
                pub = (elem.findtext("pubDate") or "").strip()
                author = (elem.findtext("author") or "").strip()
                if not title or not link:
                    continue
                if q_tokens and not any(tok in f"{title} {desc}".lower() for tok in q_tokens):
                    continue
                out.append(
                    build_evidence_item(
                        platform="wechat_mp",
                        url=link,
                        title=title,
                        excerpt=desc[:360],
                        author_name=author or None,
                        published_at=pub or None,
                        language="zh",
                        raw_metrics={"reads": None},
                        evidence_grade=EvidenceGrade.CURATED_DIGEST,
                    )
                )
        except Exception:
            continue
    return out


def run_opencli_bridge_wechat(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(20, int(route.params.get("limit") or 15))
    rss_items = _scan_optional_wechat_rss(route, ctx)

    cmd = ["opencli", "weixin", "search", sanitize_cli_query(route.compiled_query), "-f", "json"]
    code, raw, parsed = run_cli_json(cmd, timeout=22.0)

    gate_st, gate_msg = inspect_raw_for_false_200(raw)
    if gate_st and not rss_items:
        return AdapterResponse(raw_text=raw, error_status=gate_st, error_detail=gate_msg)

    if code != 0 and not rss_items:
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])

    rows: list[Any] = []
    if isinstance(parsed, dict) and isinstance(parsed.get("data"), list):
        rows = parsed["data"]
    elif isinstance(parsed, list):
        rows = parsed
    elif not rss_items:
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=False)

    items: list[EvidenceItem] = list(rss_items)
    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or "")
        url = str(r.get("url") or r.get("link") or "")
        excerpt = str(r.get("abstract") or r.get("summary") or r.get("excerpt") or r.get("desc") or "")
        account = str(r.get("account") or r.get("author") or r.get("source") or r.get("wx_name") or "")
        pub = r.get("date") or r.get("time") or r.get("published_at") or r.get("datetime")
        if not title and not url:
            continue
        # Public Sogou Weixin search NEVER provides true read count -> strictly keep reads=None
        raw_reads = r.get("reads") if isinstance(r.get("reads"), int) else None
        items.append(
            build_evidence_item(
                platform="wechat_mp",
                url=url,
                title=title,
                excerpt=excerpt,
                author_name=account or None,
                author_id=account or None,
                published_at=pub,
                language="zh",
                raw_metrics={"reads": raw_reads},
                evidence_grade=EvidenceGrade.SNIPPET,
            )
        )

    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(rows) == 0 and len(rss_items) == 0))
