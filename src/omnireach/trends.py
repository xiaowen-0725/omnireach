"""Multi-platform zero-key autocomplete suggestion, trend discovery, and bounded Round-2 query expander."""
from __future__ import annotations

import concurrent.futures
import json
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import quote

from omnireach.models import EvidenceItem
from omnireach.runtime import HttpTransport

INTENT_PATTERNS = [
    ("pain_question", re.compile(r"怎么|如何|报错|打不开|失败|卡顿|限流|封号|为什么|好不好|worth|fix|error|issue|how to", re.I)),
    ("comparison", re.compile(r"对比|哪个好|区别|替代|平替|\bvs\b|alternative|compare|better than", re.I)),
    ("tutorial_howto", re.compile(r"教程|模板|工作流|实战|入门|指南|保姆级|tutorial|workflow|template|guide|setup", re.I)),
    ("commercial_free", re.compile(r"免费|收费|价格|破解|会员|free|pricing|cost|open source", re.I)),
]


def classify_suggestion_intent(term: str) -> str:
    for label, rx in INTENT_PATTERNS:
        if rx.search(term):
            return label
    return "general"


def parse_bilibili_suggest_json(text: str) -> list[str]:
    try:
        data = json.loads(text)
    except Exception:
        return []
    tags = ((data.get("result") or {}).get("tag") or []) if isinstance(data, dict) else []
    out: list[str] = []
    for t in tags:
        if isinstance(t, dict) and t.get("value"):
            out.append(str(t["value"]).strip())
    return out


def parse_opensearch_suggest_json(text: str) -> list[str]:
    """Parse OpenSearch-style `[query, [sug1, sug2, ...]]` returned by Google, YouTube, and Baidu."""
    try:
        data = json.loads(text)
    except Exception:
        return []
    if isinstance(data, list) and len(data) >= 2 and isinstance(data[1], list):
        return [str(x).strip() for x in data[1] if isinstance(x, str) and x.strip()]
    return []


def parse_google_trends_rss(xml_text: str, limit: int = 15) -> list[dict[str, Any]]:
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return []
    items: list[dict[str, Any]] = []
    for item in root.findall(".//item")[:limit]:
        title = (item.findtext("title") or "").strip()
        if not title:
            continue
        traffic = ""
        for child in item:
            if child.tag.endswith("approx_traffic") and child.text:
                traffic = child.text.strip()
        pub = (item.findtext("pubDate") or "").strip()
        items.append({"term": title, "approx_traffic": traffic, "published_at": pub})
    return items


def fetch_bilibili_suggest(query: str, http: HttpTransport) -> list[str]:
    url = f"https://s.search.bilibili.com/main/suggest?term={quote(query)}"
    code, text, _h, _ra = http.get(url, timeout=6.0, use_etag=True)
    return parse_bilibili_suggest_json(text) if code == 200 else []


def fetch_youtube_suggest(query: str, http: HttpTransport) -> list[str]:
    url = f"https://suggestqueries.google.com/complete/search?client=firefox&ds=yt&q={quote(query)}"
    code, text, _h, _ra = http.get(url, timeout=6.0, use_etag=True)
    return parse_opensearch_suggest_json(text) if code == 200 else []


def fetch_google_suggest(query: str, http: HttpTransport) -> list[str]:
    url = f"https://suggestqueries.google.com/complete/search?client=firefox&q={quote(query)}"
    code, text, _h, _ra = http.get(url, timeout=6.0, use_etag=True)
    return parse_opensearch_suggest_json(text) if code == 200 else []


def fetch_baidu_suggest(query: str, http: HttpTransport) -> list[str]:
    url = f"https://suggestion.baidu.com/su?wd={quote(query)}&action=opensearch&ie=utf-8"
    code, text, _h, _ra = http.get(url, timeout=6.0, use_etag=True)
    return parse_opensearch_suggest_json(text) if code == 200 else []


def fetch_google_trends(http: HttpTransport, geo: str = "US", limit: int = 15) -> list[dict[str, Any]]:
    url = f"https://trends.google.com/trending/rss?geo={quote(geo.upper())}"
    code, text, _h, _ra = http.get(url, timeout=8.0, use_etag=True)
    return parse_google_trends_rss(text, limit=limit) if code == 200 else []


def _clean_suggest_query(query: str) -> str:
    """Strip emoji and trailing punctuation that cause zero-hit responses on autocomplete endpoints."""
    cleaned = re.sub(r"[^\w\u4e00-\u9fff\s+-]", " ", str(query or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def collect_suggestions(
    query: str,
    http: HttpTransport,
    sources: list[str] | None = None,
    geo: str = "US",
) -> dict[str, Any]:
    """Fetch and merge multi-platform autocomplete suggestions and optional Google Trends RSS."""
    active_sources = sources or ["bilibili", "youtube", "google", "baidu"]
    clean_q = _clean_suggest_query(query) or query.strip()
    raw_by_source: dict[str, list[str]] = {}
    trends_list: list[dict[str, Any]] = []
    errors: dict[str, str] = {}

    dispatch = {
        "bilibili": lambda: fetch_bilibili_suggest(clean_q, http),
        "youtube": lambda: fetch_youtube_suggest(clean_q, http),
        "google": lambda: fetch_google_suggest(clean_q, http),
        "baidu": lambda: fetch_baidu_suggest(clean_q, http),
    }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(active_sources))) as pool:
        futs: dict[concurrent.futures.Future[Any], str] = {}
        for src in active_sources:
            s_low = src.strip().lower()
            if s_low in dispatch:
                futs[pool.submit(dispatch[s_low])] = s_low
            elif s_low == "trends":
                futs[pool.submit(fetch_google_trends, http, geo, 12)] = "trends"

        for fut, src_name in futs.items():
            try:
                res = fut.result(timeout=9.0)
                if src_name == "trends":
                    trends_list = res
                else:
                    raw_by_source[src_name] = res
            except Exception as exc:
                errors[src_name] = str(exc)

    merged: dict[str, dict[str, Any]] = {}
    seed_low = query.strip().lower()
    for src_name, terms in raw_by_source.items():
        for rank, term in enumerate(terms, start=1):
            key = term.strip().lower()
            if not key or key == seed_low:
                continue
            if key not in merged:
                merged[key] = {
                    "term": term.strip(),
                    "intent": classify_suggestion_intent(term),
                    "sources": [src_name],
                    "best_rank": rank,
                }
            else:
                if src_name not in merged[key]["sources"]:
                    merged[key]["sources"].append(src_name)
                merged[key]["best_rank"] = min(merged[key]["best_rank"], rank)

    intent_priority = {"pain_question": 3, "comparison": 2, "tutorial_howto": 2, "commercial_free": 1, "general": 0}
    ranked = sorted(
        merged.values(),
        key=lambda x: (len(x["sources"]), intent_priority.get(x["intent"], 0), -x["best_rank"]),
        reverse=True,
    )
    return {
        "query": query,
        "sources_requested": active_sources,
        "ranked_suggestions": ranked,
        "by_source": raw_by_source,
        "google_trends": trends_list,
        "errors": errors,
    }


def discover_round2_terms(
    seed_query: str,
    round1_items: list[EvidenceItem],
    http: HttpTransport,
    exclude_terms: set[str] | None = None,
    max_terms: int = 2,
) -> list[str]:
    """Bounded Round-2 term discovery combining autocomplete pain intents + Round-1 question comments."""
    if max_terms <= 0:
        return []
    excl = {t.strip().lower() for t in (exclude_terms or set())}
    excl.add(seed_query.strip().lower())
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", seed_query))
    sources = ["bilibili", "baidu"] if has_cjk else ["youtube", "google"]

    candidates: list[str] = []
    try:
        sug = collect_suggestions(seed_query, http, sources=sources)
        for entry in sug.get("ranked_suggestions") or []:
            term = str(entry["term"]).strip()
            if term.lower() in excl or len(term) < 3:
                continue
            candidates.append(term)
            if len(candidates) >= max_terms:
                return candidates[:max_terms]
    except Exception:
        pass

    # Fallback: harvest concise phrases from Round-1 question comments if autocomplete yielded fewer than max_terms
    for it in round1_items:
        for c in it.top_comments:
            if c.is_question and 4 <= len(c.text) <= 22 and c.text.lower() not in excl:
                candidates.append(c.text)
                excl.add(c.text.lower())
                if len(candidates) >= max_terms:
                    return candidates[:max_terms]
    return candidates[:max_terms]
