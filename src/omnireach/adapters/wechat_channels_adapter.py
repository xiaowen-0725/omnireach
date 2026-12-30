"""WeChat Channels (微信视频号) adapter: embedded card extraction from WeChat MP + wx-downloader status bridge."""
from __future__ import annotations

import json
import subprocess

from omnireach.adapters.common import build_evidence_item
from omnireach.adapters.declarative import parse_exa_text_blocks
from omnireach.hygiene import extract_wechat_channels_refs
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem, Observation
from omnireach.runtime import AdapterResponse, ExecutionContext


def check_wx_downloader_status() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["wx-downloader", "status"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        out = ((proc.stdout or "") + " " + (proc.stderr or "")).strip()
        logged_in = proc.returncode == 0 and any(k in out.lower() for k in ("logged in", "已登录", "已保存", "valid", "有效"))
        return logged_in, out[:180]
    except Exception as exc:
        return False, str(exc)


def run_wx_downloader_bridge(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    """Discover WeChat Channels videos embedded inside WeChat MP articles & check local wx-downloader readiness."""
    wx_ready, wx_msg = check_wx_downloader_status()
    limit = min(8, int(route.params.get("limit") or 8))
    q = f"site:mp.weixin.qq.com 视频号 {route.compiled_query}".strip()
    expr = f"exa.web_search_exa(query: {json.dumps(q, ensure_ascii=False)}, numResults: {limit})"
    try:
        proc = subprocess.run(
            ["mcporter", "call", expr],
            capture_output=True,
            text=True,
            timeout=18.0,
            check=False,
        )
    except FileNotFoundError:
        return AdapterResponse(
            error_status=AttemptStatus.ENV_OFFLINE,
            error_detail=f"mcporter unavailable for WeChat Channels card bridge (wx-downloader: {wx_msg})",
        )

    raw = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr and not proc.stdout else "")
    if proc.returncode != 0:
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:200])

    mp_items = parse_exa_text_blocks(raw, "wechat_mp")
    items: list[EvidenceItem] = []
    for mp in mp_items:
        blob = f"{mp.title}\n{mp.excerpt}\n{mp.body or ''}"
        refs = extract_wechat_channels_refs(blob)
        if not refs and "视频号" not in blob:
            continue
        first_ref = refs[0] if refs else {"kind": "mp_video_mention", "value": mp.canonical_url}
        ev = build_evidence_item(
            platform="wechat_channels",
            url=first_ref["value"] if first_ref["kind"] == "channels_url" else mp.canonical_url,
            title=mp.title,
            excerpt=mp.excerpt,
            author_name=(first_ref["value"] if first_ref["kind"] == "channels_author" else mp.author.get("name")),
            published_at=mp.published_at,
            language="zh",
            evidence_grade=EvidenceGrade.SNIPPET,
        )
        ev.observations.append(
            Observation(
                source_provider="wx_downloader_bridge",
                kind="embedded_card",
                label=f"Extracted via WeChat MP ({first_ref['kind']}; wx-downloader={'ready' if wx_ready else 'not_logged_in'})",
                url=mp.canonical_url,
            )
        )
        items.append(ev)

    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(items) == 0))
