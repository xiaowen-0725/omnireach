"""Phase 3 Discussion & Pain-Point Deep-Dive Processor (`read_discussions`).

Fetches raw user comments/issues across Bilibili, Hacker News, V2EX, GitHub, and OpenCLI-bridged sites,
and clusters them deterministically (zero-LLM) into pain complaints, pricing friction, how-to demand,
feature wishes, competitor comparisons, and praise — strictly tagged `evidence_grade: raw_comments`.
"""
from __future__ import annotations

import concurrent.futures
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from omnireach.adapters.bilibili_adapter import BILI_HEADERS
from omnireach.adapters.common import extract_json_payload, run_cli_json
from omnireach.hygiene import classify_comment, infer_platform_from_url, parse_metric_count
from omnireach.runtime import HttpTransport, probe_opencli_bridge
from omnireach.state import StateStore

CLUSTER_LABELS = {
    "pain_complaint": "痛点吐槽与故障反馈 (Pain & Bugs)",
    "pricing_concern": "价格、额度与成本摩擦 (Pricing & Limits)",
    "how_to_demand": "实操求助与模板需求 (How-To & Template Demand)",
    "feature_wish": "功能许愿与自动化诉求 (Feature Wishes)",
    "alternative_comparison": "竞品对比与迁移意向 (Alternatives & Switching)",
    "positive_praise": "正向口碑与高价值亮点 (Positive Praise)",
}

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "are", "was", "not", "but", "you", "your",
    "they", "their", "what", "when", "where", "which", "about", "just", "like", "more", "some", "very",
    "into", "than", "then", "them", "only", "also", "been", "being", "will", "would", "could", "should",
    "can", "all", "any", "has", "had", "its", "out", "one", "two", "use", "using", "used", "get", "make",
    "http", "https", "www", "com", "org", "html", "quot", "amp", "href", "rel", "nofollow",
    "这个", "那个", "就是", "还是", "但是", "因为", "所以", "如果", "可以", "没有", "不是", "一个",
    "什么", "感觉", "觉得", "现在", "已经", "真的", "其实", "非常", "比较", "一下", "我们", "你们", "他们",
}


@dataclass
class RawDiscussionEntry:
    platform: str
    source_url: str
    source_title: str
    text: str
    author: str | None = None
    likes: int | None = None
    is_question: bool = False
    pain_tags: list[str] = field(default_factory=list)
    evidence_grade: str = "raw_comments"


def _make_entry(platform: str, source_url: str, source_title: str, raw_text: str, likes: Any = None, author: str | None = None) -> RawDiscussionEntry | None:
    sample = classify_comment(raw_text, likes=likes, author=author)
    if not sample.text or len(sample.text) < 4:
        return None
    return RawDiscussionEntry(
        platform=platform,
        source_url=source_url,
        source_title=source_title,
        text=sample.text,
        author=sample.author,
        likes=sample.likes,
        is_question=sample.is_question,
        pain_tags=list(sample.pain_tags),
        evidence_grade="raw_comments",
    )


def fetch_url_discussions(
    url: str,
    http: HttpTransport,
    source_title: str = "",
    opencli_online: bool = False,
    limit: int = 25,
) -> tuple[list[RawDiscussionEntry], str]:
    """Fetch raw comments/issues for a single URL. Returns (entries, status_note)."""
    plat = infer_platform_from_url(url, fallback="web_global")

    # 1. Bilibili video comments via public `api.bilibili.com`
    if plat == "bilibili":
        m = re.search(r"(BV[0-9A-Za-z]+)", url)
        if not m:
            return [], "missing_bvid"
        bvid = m.group(1)
        c1, t1, _, _ = http.get(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", headers=BILI_HEADERS, timeout=6.0, use_etag=True)
        if c1 != 200:
            return [], f"bilibili_view_http_{c1}"
        d1 = extract_json_payload(t1)
        vdata = (d1 or {}).get("data") if isinstance(d1, dict) else None
        if not isinstance(vdata, dict) or not vdata.get("aid"):
            return [], "bilibili_no_aid"
        aid = vdata["aid"]
        title = source_title or str(vdata.get("title") or bvid)
        c2, t2, _, _ = http.get(
            f"https://api.bilibili.com/x/v2/reply?type=1&oid={aid}&sort=1&ps={min(20, limit)}",
            headers=BILI_HEADERS,
            timeout=6.0,
            use_etag=True,
        )
        if c2 != 200:
            return [], f"bilibili_reply_http_{c2}"
        d2 = extract_json_payload(t2)
        replies = ((d2 or {}).get("data") or {}).get("replies") if isinstance(d2, dict) else None
        out: list[RawDiscussionEntry] = []
        for rp in (replies or [])[:limit]:
            if not isinstance(rp, dict):
                continue
            msg = (rp.get("content") or {}).get("message")
            uname = (rp.get("member") or {}).get("uname")
            ent = _make_entry("bilibili", url, title, str(msg or ""), likes=rp.get("like"), author=uname)
            if ent:
                out.append(ent)
        return out, "ok"

    # 2. Hacker News story comments via Algolia items API (zero-key)
    if plat == "hn":
        m = re.search(r"id=(\d+)", url)
        if not m:
            return [], "missing_hn_id"
        oid = m.group(1)
        code, text, _, _ = http.get(f"https://hn.algolia.com/api/v1/items/{oid}", timeout=8.0, use_etag=True)
        if code != 200:
            return [], f"hn_item_http_{code}"
        data = extract_json_payload(text)
        if not isinstance(data, dict):
            return [], "hn_parse_error"
        title = source_title or str(data.get("title") or f"HN #{oid}")
        out = []

        def _walk_hn(children: list[Any], depth: int) -> None:
            for ch in children:
                if len(out) >= limit:
                    return
                if not isinstance(ch, dict):
                    continue
                txt = ch.get("text")
                if txt:
                    ent = _make_entry("hn", url, title, str(txt), likes=ch.get("points"), author=ch.get("author"))
                    if ent:
                        out.append(ent)
                if depth < 1 and isinstance(ch.get("children"), list):
                    _walk_hn(ch["children"][:3], depth + 1)

        _walk_hn(data.get("children") or [], 0)
        return out, "ok"

    # 3. V2EX topic replies via public JSON API (zero-key)
    if plat == "v2ex":
        m = re.search(r"v2ex\.com/t/(\d+)", url)
        if not m:
            return [], "missing_v2ex_id"
        tid = m.group(1)
        code, text, _, _ = http.get(f"https://www.v2ex.com/api/replies/show.json?topic_id={tid}", timeout=8.0, use_etag=True)
        if code != 200:
            return [], f"v2ex_http_{code}"
        rows = extract_json_payload(text)
        if not isinstance(rows, list):
            return [], "v2ex_parse_error"
        title = source_title or f"V2EX #{tid}"
        out = []
        for r in rows[:limit]:
            if not isinstance(r, dict):
                continue
            mem = r.get("member") if isinstance(r.get("member"), dict) else {}
            ent = _make_entry("v2ex", url, title, str(r.get("content") or ""), likes=None, author=mem.get("username"))
            if ent:
                out.append(ent)
        return out, "ok"

    # 4. GitHub repository top-commented open issues via `gh api` (developer bug/feature/pricing pain!)
    if plat == "github":
        m = re.search(r"github\.com/([^/]+/[^/?#]+)", url)
        if not m:
            return [], "missing_github_repo"
        repo = m.group(1).removesuffix(".git")
        code, _raw, parsed = run_cli_json(
            ["gh", "api", f"repos/{repo}/issues?state=open&sort=comments&direction=desc&per_page={min(20, limit)}"],
            timeout=14.0,
        )
        if code != 0 or not isinstance(parsed, list):
            return [], "gh_issues_failed"
        title = source_title or repo
        out = []
        for iss in parsed[:limit]:
            if not isinstance(iss, dict) or iss.get("pull_request"):
                continue
            ititle = str(iss.get("title") or "")
            raw_body = str(iss.get("body") or "")
            # Strip GitHub issue-template checklist boilerplate so recurring pain terms stay pure signal
            clean_body_lines = [
                ln.strip()
                for ln in raw_body.splitlines()
                if ln.strip()
                and not re.match(r"^#+\s*preflight\s+checklist", ln.strip(), re.I)
                and not re.match(r"^-\s*\[[ xX]\]\s*i\s+have\s+(?:searched|checked|verified)", ln.strip(), re.I)
            ]
            ibody = " ".join(clean_body_lines)[:180]
            user = (iss.get("user") or {}).get("login") if isinstance(iss.get("user"), dict) else None
            iss_url = str(iss.get("html_url") or url)
            ent = _make_entry("github", iss_url, title, f"{ititle} — {ibody}".strip(" —"), likes=iss.get("comments"), author=user)
            if ent:
                out.append(ent)
        return out, "ok"

    # 5. OpenCLI-bridged sites (YouTube, Xiaohongshu, Zhihu, Weibo) when Chrome bridge is online
    if plat in ("youtube", "xiaohongshu", "zhihu", "weibo"):
        if not opencli_online:
            return [], "opencli_bridge_offline"
        cmd_map = {
            "youtube": ["opencli", "youtube", "comments", url, "-f", "json"],
            "xiaohongshu": ["opencli", "xiaohongshu", "comments", url, "-f", "json"],
            "zhihu": ["opencli", "zhihu", "answer-comments", url, "-f", "json"],
            "weibo": ["opencli", "weibo", "comments", url, "-f", "json"],
        }
        code, _raw, parsed = run_cli_json(cmd_map[plat], timeout=18.0)
        if code != 0:
            return [], f"opencli_{plat}_failed"
        rows = parsed.get("data") if isinstance(parsed, dict) and isinstance(parsed.get("data"), list) else (parsed if isinstance(parsed, list) else [])
        out = []
        for r in rows[:limit]:
            if not isinstance(r, dict):
                continue
            txt = str(r.get("text") or r.get("content") or r.get("comment") or "")
            likes_val, _ = parse_metric_count(r.get("likes") or r.get("like_count"))
            author = r.get("author") or r.get("user")
            if isinstance(author, dict):
                author = author.get("name") or author.get("nickname")
            ent = _make_entry(plat, url, source_title or url, txt, likes=likes_val, author=str(author) if author else None)
            if ent:
                out.append(ent)
        return out, "ok"

    return [], "unsupported_discussion_platform"


def _extract_recurring_terms(entries: list[RawDiscussionEntry], top_k: int = 12) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    pain_entries = [
        e for e in entries if e.is_question or any(t in e.pain_tags for t in ("pain_complaint", "pricing_concern", "how_to_demand", "alternative_comparison", "feature_wish"))
    ] or entries

    for e in pain_entries:
        seen_in_doc: set[str] = set()
        # ASCII technical / product tokens (3+ chars)
        for m in re.finditer(r"[A-Za-z][A-Za-z0-9_+-]{2,}", e.text):
            tok = m.group(0).lower()
            if tok not in STOPWORDS and not tok.isdigit():
                seen_in_doc.add(tok)
        # CJK 2-4 char segments around common pain/topic words
        for m in re.finditer(r"[\u4e00-\u9fff]{2,4}", e.text):
            seg = m.group(0)
            if seg not in STOPWORDS:
                seen_in_doc.add(seg)
        for tok in seen_in_doc:
            counts[tok] += 1

    return [{"term": term, "doc_freq": cnt} for term, cnt in counts.most_common(top_k) if cnt >= 2]


def cluster_discussions(entries: list[RawDiscussionEntry], source_summary: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Deterministically cluster raw comments into ranked pain/demand buckets with quotes and signals."""
    # Deduplicate identical comments from same source URL
    deduped: list[RawDiscussionEntry] = []
    seen_keys: set[tuple[str, str]] = set()
    for e in entries:
        key = (e.source_url, e.text[:100].lower())
        if key not in seen_keys:
            seen_keys.add(key)
            deduped.append(e)

    total = len(deduped)
    distinct_authors = len({f"{e.platform}:{e.author.lower()}" for e in deduped if e.author})
    question_count = sum(1 for e in deduped if e.is_question)

    buckets: dict[str, list[RawDiscussionEntry]] = {k: [] for k in CLUSTER_LABELS}
    unclassified: list[RawDiscussionEntry] = []
    for e in deduped:
        if not e.pain_tags:
            unclassified.append(e)
            continue
        for tag in e.pain_tags:
            if tag in buckets:
                buckets[tag].append(e)

    ranked_clusters: list[dict[str, Any]] = []
    for cid, items in buckets.items():
        if not items:
            continue
        items_sorted = sorted(items, key=lambda x: ((x.likes or 0), 1 if x.is_question else 0), reverse=True)
        total_likes = sum((x.likes or 0) for x in items_sorted)
        score = round(len(items_sorted) * 10.0 + sum(math.log1p(max(0, x.likes or 0)) for x in items_sorted), 2)
        ranked_clusters.append(
            {
                "cluster_id": cid,
                "label": CLUSTER_LABELS[cid],
                "count": len(items_sorted),
                "share": round(len(items_sorted) / float(max(1, total)), 3),
                "total_likes": total_likes,
                "cluster_score": score,
                "platforms": sorted({x.platform for x in items_sorted}),
                "distinct_authors": len({f"{x.platform}:{x.author.lower()}" for x in items_sorted if x.author}),
                "representative_quotes": [
                    {
                        "platform": q.platform,
                        "author": q.author,
                        "likes": q.likes,
                        "is_question": q.is_question,
                        "text": q.text,
                        "source_url": q.source_url,
                        "source_title": q.source_title,
                    }
                    for q in items_sorted[:5]
                ],
            }
        )

    ranked_clusters.sort(key=lambda c: c["cluster_score"], reverse=True)

    # Generate deterministic actionable signals
    by_id = {c["cluster_id"]: c for c in ranked_clusters}
    signals: list[str] = []
    if total == 0:
        signals.append("No raw comments retrieved; verify target URLs or enable browser bridge for login-gated platforms.")
    else:
        if by_id.get("pricing_concern", {}).get("share", 0.0) >= 0.12:
            signals.append(f"Pricing/quota friction detected ({by_id['pricing_concern']['count']}/{total} comments): high sensitivity to limits or subscription cost.")
        if by_id.get("pain_complaint", {}).get("share", 0.0) >= 0.20:
            signals.append(f"Significant bug/experience complaints ({by_id['pain_complaint']['count']}/{total} comments): strong product-fix or teardown angle.")
        if by_id.get("how_to_demand", {}).get("share", 0.0) >= 0.15 or (question_count / float(total)) >= 0.25:
            signals.append(f"Active how-to/question demand ({question_count}/{total} questions): strong tutorial/workflow content opportunity.")
        if by_id.get("alternative_comparison", {}).get("share", 0.0) >= 0.10:
            signals.append(f"Active alternative/switching intent ({by_id['alternative_comparison']['count']}/{total} comments): high value for side-by-side comparison.")
        if not signals:
            signals.append(f"Collected {total} raw comments across {distinct_authors} authors; general discussion without a single dominant complaint spike.")

    return {
        "evidence_grade": "raw_comments",
        "raw_comments_count": total,
        "distinct_authors": distinct_authors,
        "question_count": question_count,
        "question_ratio": round(question_count / float(max(1, total)), 3) if total else 0.0,
        "unclassified_count": len(unclassified),
        "clusters": ranked_clusters,
        "recurring_terms": _extract_recurring_terms(deduped),
        "actionable_signals": signals,
        "sources": source_summary or [],
    }


def analyze_run_discussions(
    run_id: str,
    state: StateStore,
    http: HttpTransport,
    top_n: int = 5,
    limit_per_item: int = 20,
    no_browser: bool = False,
) -> dict[str, Any] | None:
    """Mine & cluster raw discussions across top discussable items from a completed run."""
    saved = state.load_run(run_id)
    if not saved:
        return None
    env = saved["envelope"]
    items = env.get("items") or []
    opencli_ok = False if no_browser else probe_opencli_bridge()[0]

    entries: list[RawDiscussionEntry] = []
    # 1. Include any already-harvested top_comments stored in the run envelope
    for it in items:
        url = str(it.get("canonical_url") or "")
        plat = str(it.get("platform") or "web_global")
        title = str(it.get("title") or url)
        for c in it.get("top_comments") or []:
            if isinstance(c, dict) and c.get("text"):
                ent = _make_entry(plat, url, title, str(c["text"]), likes=c.get("likes"), author=c.get("author"))
                if ent:
                    entries.append(ent)

    # 2. Select top N live-fetchable URLs (prioritizing zero-key bilibili/hn/v2ex/github, then opencli if online)
    zero_key_plats = {"bilibili", "hn", "v2ex", "github"}
    bridge_plats = {"youtube", "xiaohongshu", "zhihu", "weibo"} if opencli_ok else set()
    eligible = [
        it for it in items if str(it.get("platform") or "") in (zero_key_plats | bridge_plats) and it.get("canonical_url")
    ][:top_n]

    source_summary: list[dict[str, Any]] = []
    if eligible:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(eligible))) as pool:
            futs = {
                pool.submit(
                    fetch_url_discussions,
                    str(it["canonical_url"]),
                    http,
                    str(it.get("title") or ""),
                    opencli_ok,
                    limit_per_item,
                ): it
                for it in eligible
            }
            for fut, it in futs.items():
                try:
                    fetched, status_note = fut.result(timeout=18.0)
                    entries.extend(fetched)
                    source_summary.append(
                        {
                            "platform": it.get("platform"),
                            "title": it.get("title"),
                            "url": it.get("canonical_url"),
                            "fetched_count": len(fetched),
                            "status": status_note,
                        }
                    )
                except Exception as exc:
                    source_summary.append(
                        {
                            "platform": it.get("platform"),
                            "title": it.get("title"),
                            "url": it.get("canonical_url"),
                            "fetched_count": 0,
                            "status": f"error: {exc}",
                        }
                    )

    report = cluster_discussions(entries, source_summary=source_summary)
    report["run_id"] = run_id
    return report
