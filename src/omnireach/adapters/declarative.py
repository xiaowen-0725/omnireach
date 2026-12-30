"""Declarative HTTP, Curated Hub (AIHOT), MCP (Exa / RedFox), and Broker Gateway (Monid / Glasser) adapters."""
from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any
from urllib.parse import urlencode

from omnireach.adapters.common import build_evidence_item, extract_json_payload
from omnireach.hygiene import unwrap_aggregator_item
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem, Observation
from omnireach.runtime import AdapterResponse, ExecutionContext


def _concise_aihot_query(q: str) -> str:
    """AIHOT's ?q= endpoint performs best on 1-2 core entity/topic tokens rather than 5-word boolean sentences."""
    cleaned = q.replace('"', "").strip()
    if not cleaned:
        return ""
    tokens = cleaned.split()
    if len(tokens) <= 2:
        return cleaned
    # Drop generic filler suffixes that over-constrain AIHOT's title/summary matcher
    stop = {"workflow", "architecture", "automation", "generator", "analysis", "ai", "tool", "tools"}
    core = [t for t in tokens if t.lower() not in stop]
    return " ".join((core or tokens)[:2])


def run_aihot(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    prov = ctx.kb.providers.get("aihot") or {}
    base_url = str(prov.get("base_url") or "https://aihot.news").rstrip("/")
    headers = dict(prov.get("headers") or {"User-Agent": "aihot-api/2.0.0"})
    status_map = prov.get("status_map") or {"429": "15m", "566": "1h", "567": "1h"}
    limit = int(route.params.get("limit") or 15)
    operation = route.params.get("operation") or "search_content"

    if route.endpoint_id == "hot_topics":
        url = f"{base_url}/api/v1/hot-topics"
        code, text, _hdrs, ra = ctx.http.get(url, headers=headers, timeout=18.0, use_etag=True, status_map=status_map)
        if code in (429, 566, 567):
            return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail=f"AIHOT HTTP {code}")
        if code == 406:
            return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail="AIHOT HTTP 406 compression_required")
        if code >= 500:
            return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.TIMEOUT, error_detail=f"AIHOT transient HTTP {code}")
        if code >= 400:
            return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=f"AIHOT HTTP {code}")
        data = extract_json_payload(text)
        if not isinstance(data, dict):
            return AdapterResponse(raw_text=text, items=[], explicitly_empty=False)
        topics = data.get("topics") if isinstance(data.get("topics"), list) else (data.get("items") or [])
        items: list[EvidenceItem] = []
        q_low = route.compiled_query.strip().lower()
        for rank_idx, tp in enumerate(topics, start=1):
            if not isinstance(tp, dict):
                continue
            title = str(tp.get("title") or tp.get("topic") or tp.get("name") or "")
            summary = str(tp.get("summary") or tp.get("description") or "")
            if operation != "hot_rankings" and q_low:
                tokens = [t for t in q_low.split() if len(t) >= 2]
                hay = f"{title} {summary}".lower()
                if tokens and not any(tok in hay for tok in tokens):
                    continue
            links_obj = tp.get("links") if isinstance(tp.get("links"), dict) else {}
            orig_url = str(links_obj.get("original") or tp.get("url") or links_obj.get("story") or links_obj.get("aihot") or "")
            story_url = str(links_obj.get("story") or links_obj.get("aihot") or orig_url)
            if not orig_url:
                slug = tp.get("slug") or tp.get("id") or rank_idx
                orig_url = f"{base_url}/topics/{slug}"
            src_obj = tp.get("source") if isinstance(tp.get("source"), dict) else {}
            src_name = str(src_obj.get("name") or "")
            score_val = tp.get("score") or tp.get("signalCount") or tp.get("heat")
            src_cnt = tp.get("sourceCount")
            pub_ts = tp.get("updatedAt") or tp.get("publishedAt") or tp.get("createdAt") or tp.get("discoveredAt")
            ev = build_evidence_item(
                platform="aihot",
                url=orig_url,
                title=title,
                excerpt=summary,
                native_id=str(tp.get("id") or f"topic_{rank_idx}"),
                author_name=src_name or None,
                published_at=pub_ts,
                raw_metrics={"score": score_val},
                evidence_grade=EvidenceGrade.CURATED_DIGEST,
            )
            cluster_note = f" ({src_cnt} sources, {score_val} signals)" if src_cnt else (f" (score={score_val})" if score_val is not None else "")
            ev.observations.append(
                Observation(
                    source_provider="aihot:hot_topics",
                    kind="ranking",
                    label=f"AIHOT Hot Topic #{tp.get('rank') or rank_idx}{cluster_note}",
                    rank=int(tp.get("rank") or rank_idx),
                    score=float(score_val) if isinstance(score_val, (int, float)) else None,
                    url=story_url,
                )
            )
            unwrap_aggregator_item("aihot", ev, original_url=orig_url, source_name=src_name)
            items.append(ev)
            if len(items) >= limit:
                break
        return AdapterResponse(raw_text=text, items=items, explicitly_empty=isinstance(topics, list) and len(items) == 0)

    # Default endpoint: `/api/v1/items`
    q_param = "" if operation == "hot_rankings" else _concise_aihot_query(route.compiled_query)
    q_dict: dict[str, Any] = {
        "window": route.params.get("window") or "7d",
        "limit": min(30, limit),
    }
    if q_param:
        q_dict["q"] = q_param
        q_dict["mode"] = route.params.get("mode") or "all"
    url = f"{base_url}/api/v1/items?{urlencode(q_dict)}"
    code, text, _hdrs, ra = ctx.http.get(url, headers=headers, timeout=20.0, use_etag=True, status_map=status_map)
    if code in (429, 566, 567):
        return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail=f"AIHOT HTTP {code}")
    if code == 406:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail="AIHOT HTTP 406 compression_required")
    if code >= 400:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=f"AIHOT HTTP {code}")

    data = extract_json_payload(text)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return AdapterResponse(raw_text=text, items=[], explicitly_empty=False)

    raw_list = data["items"]
    items = []
    for idx, entry in enumerate(raw_list, start=1):
        if not isinstance(entry, dict):
            continue
        links = entry.get("links") if isinstance(entry.get("links"), dict) else {}
        orig_url = str(links.get("original") or entry.get("url") or links.get("aihot") or "")
        aihot_url = str(links.get("aihot") or orig_url)
        src_obj = entry.get("source") if isinstance(entry.get("source"), dict) else {}
        src_name = str(src_obj.get("name") or entry.get("sourceName") or "")
        title = str(entry.get("title") or entry.get("originalTitle") or "")
        summary = str(entry.get("summary") or "")
        score_val = entry.get("score")
        selected = bool(entry.get("selected"))
        reason = str(entry.get("reason") or "")
        cat = str(entry.get("category") or "tech")

        ev = build_evidence_item(
            platform="aihot",
            url=orig_url,
            title=title,
            excerpt=summary,
            native_id=str(entry.get("id") or idx),
            author_name=src_name or None,
            published_at=entry.get("publishedAt") or entry.get("discoveredAt"),
            discovered_at=entry.get("discoveredAt"),
            raw_metrics={"score": score_val},
            evidence_grade=EvidenceGrade.CURATED_DIGEST,
        )
        ev.observations.append(
            Observation(
                source_provider="aihot",
                kind="editorial_pick" if selected else "ranking",
                label=f"AIHOT {'精选' if selected else '收录'} ({cat}, score={score_val})" + (f": {reason}" if reason else ""),
                rank=idx,
                score=float(score_val) if isinstance(score_val, (int, float)) else None,
                url=aihot_url,
                observed_at=ev.discovered_at,
            )
        )
        unwrap_aggregator_item("aihot", ev, original_url=orig_url, source_name=src_name)
        items.append(ev)

    return AdapterResponse(raw_text=text, items=items, explicitly_empty=(len(raw_list) == 0))


_EXA_TITLE_SPLIT_RE = re.compile(r"(?:^|\n)Title:\s*", re.M)


def parse_exa_text_blocks(raw_text: str, target_platform: str) -> list[EvidenceItem]:
    """Parse mcporter `exa.web_search_exa` text output blocks into typed EvidenceItems."""
    if not raw_text or "Title:" not in raw_text:
        return []
    chunks = _EXA_TITLE_SPLIT_RE.split(raw_text)
    items: list[EvidenceItem] = []
    for chunk in chunks[1:]:
        lines = chunk.splitlines()
        if not lines:
            continue
        title = lines[0].strip()
        url = ""
        pub = None
        author = None
        body_lines: list[str] = []
        in_body = False
        for ln in lines[1:]:
            if not in_body:
                if ln.startswith("URL:"):
                    url = ln[4:].strip()
                elif ln.startswith("Published Date:") or ln.startswith("Published:"):
                    pub = ln.split(":", 1)[1].strip()
                elif ln.startswith("Author:"):
                    author = ln.split(":", 1)[1].strip()
                elif ln.startswith("Text:") or ln.startswith("Highlights:"):
                    in_body = True
                    tail = ln.split(":", 1)[1].strip()
                    if tail:
                        body_lines.append(tail)
            else:
                body_lines.append(ln)
        if not url or not title:
            continue
        full_txt = "\n".join(body_lines).strip()
        grade = EvidenceGrade.VERIFIED_BODY if len(full_txt) >= 500 else EvidenceGrade.SNIPPET
        ev = build_evidence_item(
            platform=target_platform,
            url=url,
            title=title,
            excerpt=full_txt[:420],
            body=full_txt[:2200] if len(full_txt) >= 500 else None,
            author_name=author,
            published_at=pub,
            evidence_grade=grade,
            infer_platform=(target_platform == "web_global"),
        )
        items.append(ev)
    return items


def run_exa_mcp(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(10, int(route.params.get("limit") or 10))
    expr = f"exa.web_search_exa(query: {json.dumps(route.compiled_query, ensure_ascii=False)}, numResults: {limit})"
    proc = subprocess.run(
        ["mcporter", "call", expr],
        capture_output=True,
        text=True,
        timeout=18.0,
        check=False,
    )
    raw = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr and not proc.stdout else "")
    if proc.returncode != 0:
        low = raw.lower()
        if "rate limit" in low or "429" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.RATE_LIMITED, error_detail=raw[:240])
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])

    # Also support JSON output if mcporter returns JSON
    parsed_json = extract_json_payload(raw)
    items: list[EvidenceItem] = []
    if isinstance(parsed_json, dict) and isinstance(parsed_json.get("results"), list):
        for r in parsed_json["results"]:
            if isinstance(r, dict) and r.get("url"):
                txt = str(r.get("text") or " ".join(r.get("highlights") or []))
                items.append(
                    build_evidence_item(
                        platform=route.platform,
                        url=str(r["url"]),
                        title=str(r.get("title") or r["url"]),
                        excerpt=txt[:420],
                        author_name=r.get("author"),
                        published_at=r.get("publishedDate"),
                        evidence_grade=EvidenceGrade.SNIPPET,
                        infer_platform=(route.platform == "web_global"),
                    )
                )
    else:
        items = parse_exa_text_blocks(raw, route.platform)

    explicitly_empty = (len(items) == 0) and (
        "no results" in raw.lower() or len(raw.strip()) < 160 or "results: []" in raw.lower()
    )
    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=explicitly_empty)


def run_jina_reader(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    target_url = route.params.get("url") or route.compiled_query
    if not target_url.startswith("http"):
        return AdapterResponse(explicitly_empty=True)
    headers = {"Accept": "text/markdown"}
    if os.environ.get("JINA_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['JINA_API_KEY']}"
    code, text, _h, ra = ctx.http.get(f"https://r.jina.ai/{target_url}", headers=headers, timeout=15.0, use_etag=True)
    if code == 429:
        return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail="Jina 429")
    if code >= 400:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=f"Jina HTTP {code}")
    first_line = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.strip()), target_url)
    ev = build_evidence_item(
        platform=route.platform,
        url=target_url,
        title=first_line,
        excerpt=text[:400],
        body=text[:2400],
        evidence_grade=EvidenceGrade.VERIFIED_BODY,
        infer_platform=True,
    )
    return AdapterResponse(raw_text=text, items=[ev])


def run_declarative_provider(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    """Universal declarative adapter for Tavily, Bocha, Metaso, GNews, RedFox MCP, GUAIKEI, DataXAPI, Monid, Glasser."""
    pid = route.provider_id
    prov = ctx.kb.providers.get(pid) or {}
    protocol = str(prov.get("protocol") or "rest_json")
    limit = int(route.params.get("limit") or 10)

    # 1. Tavily REST Search
    if pid == "tavily":
        api_key = os.environ.get("TAVILY_API_KEY", "")
        payload: dict[str, Any] = {
            "api_key": api_key,
            "query": route.compiled_query,
            "max_results": min(15, limit),
            "include_answer": False,
        }
        if route.params.get("include_domains"):
            payload["include_domains"] = route.params["include_domains"]
        if route.params.get("time_range"):
            payload["time_range"] = route.params["time_range"]
        code, text, _h, ra = ctx.http.post_json("https://api.tavily.com/search", payload, timeout=18.0)
        return _parse_generic_rest_results(route, code, text, ra, list_key="results")

    # 2. Bocha / Metaso REST Search
    if pid in ("bocha", "metaso"):
        env_name = "BOCHA_API_KEY" if pid == "bocha" else "METASO_API_KEY"
        key = os.environ.get(env_name, "")
        base_url = str(prov.get("base_url") or "").rstrip("/")
        ep_path = "/web-search" if pid == "bocha" else "/search"
        q = f"site:mp.weixin.qq.com {route.compiled_query}" if route.platform == "wechat_mp" else route.compiled_query
        code, text, _h, ra = ctx.http.post_json(
            f"{base_url}{ep_path}",
            {"query": q, "count": min(15, limit)},
            headers={"Authorization": f"Bearer {key}"},
            timeout=18.0,
        )
        return _parse_generic_rest_results(route, code, text, ra, list_key="webPages")

    # 3. GNews REST Search
    if pid == "gnews":
        key = os.environ.get("GNEWS_API_KEY", "")
        qs = urlencode({"q": route.compiled_query, "max": min(10, limit), "apikey": key})
        code, text, _h, ra = ctx.http.get(f"https://gnews.io/api/v4/search?{qs}", timeout=15.0)
        return _parse_generic_rest_results(route, code, text, ra, list_key="articles")

    # 4. RedFox Streamable HTTP MCP (`https://mcp.redfox.hk/<platform>/mcp` + `REDFOX_API_KEY` header)
    if protocol == "streamable_http_mcp" or pid == "redfox":
        key = os.environ.get("REDFOX_API_KEY", "")
        mcp_map = prov.get("mcp_endpoints") or {}
        mcp_url = str(mcp_map.get(route.platform) or f"https://mcp.redfox.hk/{route.platform}/mcp")
        rpc_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": route.endpoint_id,
                "arguments": {"keyword": route.compiled_query, "limit": limit},
            },
        }
        code, text, _h, ra = ctx.http.post_json(
            mcp_url,
            rpc_payload,
            headers={"REDFOX_API_KEY": key},
            timeout=20.0,
        )
        return _parse_generic_rest_results(route, code, text, ra, list_key="items")

    # 5. Broker Gateway (`monid` / `glasser`): two-step quote preflight -> ceiling guard -> idempotent execute
    if protocol == "broker_gateway":
        env_key = (prov.get("requires_env") or [""])[0]
        key = os.environ.get(str(env_key), "")
        base_url = str(prov.get("base_url") or "").rstrip("/")
        headers = {"Authorization": f"Bearer {key}"}
        if route.params.get("idempotency_key"):
            headers["Idempotency-Key"] = str(route.params["idempotency_key"])
        payload = {
            "capability": route.endpoint_id,
            "platform": route.platform,
            "query": route.compiled_query,
            "params": route.params,
        }
        # Optional preflight quote check when endpoint supports quote verification
        if route.params.get("require_quote", True):
            q_code, q_text, _qh, _qra = ctx.http.post_json(f"{base_url}/quote", payload, headers=headers, timeout=8.0)
            if q_code == 200:
                q_obj = extract_json_payload(q_text)
                if isinstance(q_obj, dict) and isinstance(q_obj.get("estimated_cost_usd"), (int, float)):
                    q_cost = float(q_obj["estimated_cost_usd"])
                    if ctx.intent.max_cost_usd > 0 and q_cost > ctx.intent.max_cost_usd:
                        return AdapterResponse(
                            raw_text=q_text,
                            http_status=200,
                            error_status=AttemptStatus.QUOTA_HALTED,
                            error_detail=f"Broker quote ${q_cost:.4f} exceeds max_cost_usd=${ctx.intent.max_cost_usd:.4f}",
                        )
        code, text, _h, ra = ctx.http.post_json(f"{base_url}/execute", payload, headers=headers, timeout=20.0)
        return _parse_generic_rest_results(route, code, text, ra, list_key="data")

    # 6. Generic REST JSON fallback (`guaikei`, `dataxapi`, `tophub_api`, `dailyhot`)
    env_list = prov.get("requires_env") or []
    base_url = str(prov.get("base_url") or os.environ.get("DAILYHOT_BASE_URL", "")).rstrip("/")
    if not base_url:
        return AdapterResponse(error_status=AttemptStatus.ENV_OFFLINE, error_detail=f"Missing base_url for {pid}")
    headers = {}
    if env_list and os.environ.get(str(env_list[0])):
        headers["Authorization"] = f"Bearer {os.environ[str(env_list[0])]}"
    qs = urlencode({"q": route.compiled_query, "platform": route.platform, "limit": limit})
    code, text, _h, ra = ctx.http.get(f"{base_url}/search?{qs}", headers=headers, timeout=18.0)
    return _parse_generic_rest_results(route, code, text, ra, list_key="data")


def _parse_generic_rest_results(
    route: CompiledRoute, code: int, text: str, ra: int | None, list_key: str
) -> AdapterResponse:
    if code in (401, 403):
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.AUTH_REQUIRED, error_detail=f"{route.provider_id} HTTP {code}")
    if code == 402:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.QUOTA_HALTED, error_detail=f"{route.provider_id} HTTP 402 balance exhausted")
    if code == 429:
        return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail=f"{route.provider_id} HTTP 429")
    if code >= 500:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.TIMEOUT, error_detail=f"{route.provider_id} transient HTTP {code}")
    if code >= 400:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=f"{route.provider_id} HTTP {code}")

    data = extract_json_payload(text)
    rows: list[Any] = []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        cand = data.get(list_key)
        if isinstance(cand, dict) and isinstance(cand.get("value"), list):
            rows = cand["value"]
        elif isinstance(cand, list):
            rows = cand
        else:
            for alt in ("items", "results", "data", "articles", "list"):
                if isinstance(data.get(alt), list):
                    rows = data[alt]
                    break
            # Streamable MCP result.content text JSON
            if not rows and isinstance(data.get("result"), dict):
                contents = data["result"].get("content") or []
                for c in contents:
                    if isinstance(c, dict) and c.get("text"):
                        sub = extract_json_payload(str(c["text"]))
                        if isinstance(sub, list):
                            rows = sub
                        elif isinstance(sub, dict) and isinstance(sub.get("items"), list):
                            rows = sub["items"]

    items: list[EvidenceItem] = []
    for idx, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            continue
        url = str(r.get("url") or r.get("link") or r.get("share_url") or "")
        title = str(r.get("title") or r.get("name") or r.get("desc") or "")
        if not url and not title:
            continue
        excerpt = str(r.get("content") or r.get("snippet") or r.get("summary") or r.get("description") or "")
        pub = r.get("published_date") or r.get("publishedAt") or r.get("datePublished") or r.get("publish_time")
        items.append(
            build_evidence_item(
                platform=route.platform,
                url=url or f"https://{route.platform}.local/item/{idx}",
                title=title or excerpt[:80],
                excerpt=excerpt,
                native_id=str(r.get("id") or idx),
                author_name=r.get("author") or r.get("account_name") or (r.get("source") or {}).get("name") if isinstance(r.get("source"), dict) else r.get("author"),
                author_followers=r.get("followers") or r.get("fans_count"),
                published_at=pub,
                raw_metrics={
                    "likes": r.get("likes") or r.get("digg_count"),
                    "comments": r.get("comments") or r.get("comment_count"),
                    "shares": r.get("shares") or r.get("share_count"),
                    "saves": r.get("saves") or r.get("collect_count"),
                    "views": r.get("views") or r.get("play_count"),
                    "reads": r.get("reads") or r.get("read_count"),
                    "score": r.get("score"),
                },
                evidence_grade=EvidenceGrade.PROVIDER_DIGEST,
                infer_platform=(route.platform == "web_global"),
            )
        )
    return AdapterResponse(raw_text=text, items=items, explicitly_empty=(isinstance(data, (dict, list)) and len(rows) == 0))
