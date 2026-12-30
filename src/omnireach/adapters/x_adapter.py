"""X (Twitter) adapters: OpenCLI Web GraphQL + Follow-Builders feed + twitter-cli entity posts."""
from __future__ import annotations

import statistics
from typing import Any

from omnireach.adapters.common import build_evidence_item, extract_json_payload, run_cli_json, sanitize_cli_query
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem
from omnireach.runtime import AdapterResponse, ExecutionContext


def run_opencli_bridge_x(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(25, int(route.params.get("limit") or 15))
    safe_q = sanitize_cli_query(route.compiled_query)
    cmd = ["opencli", "twitter", "search", safe_q, "-f", "json"]
    code, raw, parsed = run_cli_json(cmd, timeout=22.0)
    if code != 0:
        low = raw.lower()
        if "login" in low or "auth" in low or "401" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.AUTH_REQUIRED, error_detail=raw[:240])
        if "rate" in low or "429" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.RATE_LIMITED, error_detail=raw[:240])
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])

    rows = parsed.get("data") if isinstance(parsed, dict) and isinstance(parsed.get("data"), list) else (parsed if isinstance(parsed, list) else None)
    if rows is None:
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=False)

    items: list[EvidenceItem] = []
    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        tid = str(r.get("id") or r.get("tweet_id") or "")
        text = str(r.get("text") or r.get("full_text") or r.get("content") or r.get("title") or "")
        author_obj = r.get("author") if isinstance(r.get("author"), dict) else {}
        handle = str(author_obj.get("screenName") or author_obj.get("handle") or r.get("screen_name") or r.get("username") or r.get("author") or "").lstrip("@")
        name = str(author_obj.get("name") or r.get("author_name") or handle)
        url = str(r.get("url") or (f"https://x.com/{handle or 'i'}/status/{tid}" if tid else ""))
        if not text and not url:
            continue
        metrics_obj = r.get("metrics") if isinstance(r.get("metrics"), dict) else r
        items.append(
            build_evidence_item(
                platform="x",
                url=url,
                title=text[:140],
                excerpt=text,
                native_id=tid or None,
                author_handle=handle or None,
                author_name=name or None,
                author_followers=author_obj.get("followers"),
                published_at=r.get("createdAtISO") or r.get("created_at") or r.get("createdAt") or r.get("time"),
                raw_metrics={
                    "likes": metrics_obj.get("likes") if metrics_obj.get("likes") is not None else r.get("favorite_count"),
                    "comments": metrics_obj.get("replies") if metrics_obj.get("replies") is not None else r.get("reply_count"),
                    "shares": metrics_obj.get("retweets") if metrics_obj.get("retweets") is not None else r.get("retweet_count"),
                    "saves": metrics_obj.get("bookmarks"),
                    "views": metrics_obj.get("views"),
                },
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(rows) == 0))


def _collect_tweet_dicts(node: Any, acc: list[dict[str, Any]], parent_handle: str | None = None) -> None:
    if isinstance(node, list):
        for elem in node:
            _collect_tweet_dicts(elem, acc, parent_handle)
    elif isinstance(node, dict):
        cur_handle = str(node.get("username") or node.get("screenName") or node.get("handle") or parent_handle or "").lstrip("@") or None
        has_text = any(k in node for k in ("text", "full_text", "content"))
        has_id_or_url = any(k in node for k in ("id", "tweet_id", "url", "tweetUrl"))
        if has_text and has_id_or_url:
            enriched = dict(node)
            if cur_handle and "_parent_handle" not in enriched:
                enriched["_parent_handle"] = cur_handle
            acc.append(enriched)
            return
        for v in node.values():
            if isinstance(v, (list, dict)):
                _collect_tweet_dicts(v, acc, cur_handle)


def run_follow_builders(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    url = "https://raw.githubusercontent.com/zarazhangrui/follow-builders/main/feed-x.json"
    code, text, _h, ra = ctx.http.get(url, timeout=14.0, use_etag=True)
    if code == 429:
        return AdapterResponse(raw_text=text, http_status=code, retry_after_sec=ra, error_status=AttemptStatus.RATE_LIMITED, error_detail="GitHub raw 429")
    if code >= 400:
        return AdapterResponse(raw_text=text, http_status=code, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=f"follow-builders HTTP {code}")

    data = extract_json_payload(text)
    if data is None:
        return AdapterResponse(raw_text=text, items=[], explicitly_empty=False)

    tweet_dicts: list[dict[str, Any]] = []
    _collect_tweet_dicts(data, tweet_dicts)
    if not tweet_dicts:
        return AdapterResponse(raw_text=text, items=[], explicitly_empty=True)

    operation = route.params.get("operation") or "search_content"
    raw_q = (route.compiled_query or "").replace('"', "").lower()
    tokens = [t for t in raw_q.split() if len(t) >= 2 and t not in ("workflow", "ai", "architecture")]

    by_handle_likes: dict[str, list[int]] = {}
    items: list[EvidenceItem] = []
    limit = int(route.params.get("limit") or 15)

    for td in tweet_dicts:
        author_obj = td.get("author") if isinstance(td.get("author"), dict) else {}
        handle = str(
            author_obj.get("screenName")
            or author_obj.get("username")
            or td.get("username")
            or td.get("_parent_handle")
            or ""
        ).lstrip("@")
        likes_raw = (td.get("metrics") or {}).get("likes") if isinstance(td.get("metrics"), dict) else (td.get("likes") or td.get("favorite_count"))
        if handle and isinstance(likes_raw, (int, float)):
            by_handle_likes.setdefault(handle.lower(), []).append(int(likes_raw))

        txt = str(td.get("text") or td.get("full_text") or td.get("content") or "")
        if not txt:
            continue
        if operation != "hot_rankings" and tokens:
            hay = f"{txt} {handle}".lower()
            if not any(tok in hay for tok in tokens):
                continue

        tid = str(td.get("id") or td.get("tweet_id") or "")
        t_url = str(td.get("url") or td.get("tweetUrl") or (f"https://x.com/{handle or 'i'}/status/{tid}" if tid else ""))
        if not t_url:
            continue
        metrics_obj = td.get("metrics") if isinstance(td.get("metrics"), dict) else td
        items.append(
            build_evidence_item(
                platform="x",
                url=t_url,
                title=txt[:140],
                excerpt=txt,
                native_id=tid or None,
                author_handle=handle or None,
                author_name=str(author_obj.get("name") or handle or ""),
                published_at=td.get("createdAtISO") or td.get("createdAt") or td.get("created_at"),
                language="en",
                raw_metrics={
                    "likes": likes_raw,
                    "saves": metrics_obj.get("bookmarks"),
                    "views": metrics_obj.get("views"),
                    "comments": metrics_obj.get("replies"),
                    "shares": metrics_obj.get("retweets"),
                },
                evidence_grade=EvidenceGrade.CURATED_DIGEST,
            )
        )
        if len(items) >= limit:
            break

    baselines: dict[str, tuple[float, int]] = {}
    for h_low, l_vals in by_handle_likes.items():
        if len(l_vals) >= 5:
            baselines[f"x:{h_low}"] = (float(statistics.median(l_vals)), len(l_vals))

    return AdapterResponse(
        raw_text=text,
        items=items,
        explicitly_empty=(len(items) == 0),
        discovered_baselines=baselines,
    )


def run_twitter_cli(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    if route.endpoint_id == "search":
        code, raw, parsed = run_cli_json(["twitter", "search", sanitize_cli_query(route.compiled_query), "-n", "15", "--json"], timeout=15.0)
        low = raw.lower()
        if "404" in low or "clienttransaction" in low:
            return AdapterResponse(
                raw_text=raw,
                error_status=AttemptStatus.PROTOCOL_BROKEN,
                error_detail="twitter-cli search 404 (ClientTransaction broken)",
            )
        if code != 0 or not isinstance(parsed, dict) or not parsed.get("ok"):
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:200])

    # Capability-isolated `user_posts` endpoint
    handles = list(route.params.get("handles") or ["AnthropicAI", "OpenAIDevs"])[:2]
    raw_chunks: list[str] = []
    items: list[EvidenceItem] = []
    baselines: dict[str, tuple[float, int]] = {}
    q_tokens = [t.lower() for t in (route.compiled_query or "").replace('"', "").split() if len(t) >= 2]

    for h in handles:
        code, raw, parsed = run_cli_json(["twitter", "user-posts", h.lstrip("@"), "-n", "25", "--json"], timeout=16.0)
        raw_chunks.append(raw)
        if code != 0 or not isinstance(parsed, dict) or not isinstance(parsed.get("data"), list):
            continue
        posts = [p for p in parsed["data"] if isinstance(p, dict) and not p.get("isRetweet")]
        likes_series = [
            int((p.get("metrics") or {}).get("likes") or 0)
            for p in posts
            if isinstance((p.get("metrics") or {}).get("likes"), (int, float))
        ]
        if len(likes_series) >= 5:
            baselines[f"x:{h.lstrip('@').lower()}"] = (float(statistics.median(likes_series)), len(likes_series))

        for p in posts:
            txt = str(p.get("text") or "")
            if q_tokens and not any(tok in txt.lower() for tok in q_tokens):
                continue
            tid = str(p.get("id") or "")
            a_obj = p.get("author") if isinstance(p.get("author"), dict) else {}
            scr = str(a_obj.get("screenName") or h.lstrip("@"))
            m_obj = p.get("metrics") if isinstance(p.get("metrics"), dict) else {}
            items.append(
                build_evidence_item(
                    platform="x",
                    url=f"https://x.com/{scr}/status/{tid}" if tid else f"https://x.com/{scr}",
                    title=txt[:140],
                    excerpt=txt,
                    native_id=tid or None,
                    author_handle=scr,
                    author_name=str(a_obj.get("name") or scr),
                    published_at=p.get("createdAtISO"),
                    language="en",
                    raw_metrics={
                        "likes": m_obj.get("likes"),
                        "saves": m_obj.get("bookmarks"),
                        "views": m_obj.get("views"),
                    },
                    evidence_grade=EvidenceGrade.PLATFORM_META,
                )
            )

    combined_raw = "\n".join(raw_chunks)
    if not items and not baselines and any("error" in c.lower() for c in raw_chunks):
        return AdapterResponse(raw_text=combined_raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=combined_raw[:200])
    return AdapterResponse(raw_text=combined_raw, items=items, explicitly_empty=(len(items) == 0), discovered_baselines=baselines)
