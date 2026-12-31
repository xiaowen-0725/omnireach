"""M3: Omni-Registry & Endpoint Dialect Compiler.

Compiles structured QueryIR into platform × provider × endpoint native query strings/parameters
and explicitly reports constraint fulfillment (`native`, `post_filter`, `approximate`, `unsupported`).
"""
from __future__ import annotations

import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from typing import Any

from omnireach.models import CompiledRoute, QueryConstraints, QueryFacet, QueryIR, RetrievalMethod
from omnireach.planner import KnowledgeBase

_AI_CONTEXT_RE = re.compile(
    r"(?<![a-z0-9])(ai|llm|agent|mcp|rag|claude|gpt|codex|cursor|deepseek|gemini|grok|qwen|openai|anthropic|workbuddy)(?![a-z0-9])|人工智能|大模型|智能体|豆包",
    re.I,
)


def _since_date_str(window: str | None, now: datetime | None = None) -> str | None:
    if not window or window == "all":
        return None
    ref = now or datetime.now(timezone.utc)
    w = window.strip().lower()
    days = 7
    if w.endswith("h") and w[:-1].isdigit():
        days = max(1, (int(w[:-1]) + 23) // 24)
    elif w.endswith("d") and w[:-1].isdigit():
        days = int(w[:-1])
    return (ref - timedelta(days=days)).strftime("%Y-%m-%d")


class DialectCompiler:
    """Deterministic platform × provider × endpoint query compiler."""

    def __init__(self, kb: KnowledgeBase):
        self.kb = kb

    def provider_readiness(self, prov: dict[str, Any]) -> tuple[str, str | None]:
        """Classify provider readiness: `READY`, `DORMANT_NO_KEY`, or `MISSING_BINARY`."""
        for env_key in prov.get("requires_env") or []:
            if not os.environ.get(str(env_key)):
                return "DORMANT_NO_KEY", f"Set {env_key} to unlock"
        for bin_name in prov.get("requires_bin") or []:
            if not shutil.which(str(bin_name)):
                return "MISSING_BINARY", f"Install CLI '{bin_name}'"
        return "READY", None

    def list_dormant_slots(self) -> list[dict[str, Any]]:
        slots: list[dict[str, Any]] = []
        for pid, prov in sorted(self.kb.providers.items()):
            state, hint = self.provider_readiness(prov)
            if state == "DORMANT_NO_KEY":
                slots.append(
                    {
                        "provider_id": pid,
                        "display_name": prov.get("display_name", pid),
                        "tier": prov.get("tier", 2),
                        "platforms": prov.get("platforms", []),
                        "capabilities": prov.get("capabilities", []),
                        "unlock_hint": hint,
                    }
                )
        return slots

    def build_matrix(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for plat_id, plat_cfg in sorted(self.kb.platforms.items()):
            tracks = plat_cfg.get("tracks") or []
            entries = []
            for tr in tracks:
                for cand in tr.get("chain") or []:
                    pid = cand["provider_id"]
                    prov = self.kb.providers.get(pid) or {"provider_id": pid}
                    r_state, hint = self.provider_readiness(prov)
                    entries.append(
                        {
                            "track": tr.get("id"),
                            "provider_id": pid,
                            "endpoint_id": cand.get("endpoint_id", "default"),
                            "gear": cand.get("gear", prov.get("gear", 1)),
                            "tier": prov.get("tier", 0),
                            "readiness": "VERIFIED" if (r_state == "READY" and cand.get("verified", True)) else r_state,
                            "hint": hint,
                        }
                    )
            rows.append(
                {
                    "platform": plat_id,
                    "display_name": plat_cfg.get("display_name", plat_id),
                    "default_method": plat_cfg.get("default_method", RetrievalMethod.KEYWORD_SEARCH),
                    "routes": entries,
                }
            )
        return rows

    def compile_plan(self, intent: QueryIR, now: datetime | None = None) -> list[CompiledRoute]:
        routes: list[CompiledRoute] = []
        intent_text = " ".join(x for x in (intent.raw_query, intent.objective) if x)
        ai_context = bool(_AI_CONTEXT_RE.search(intent_text))
        for plat_id in intent.platforms:
            plat_cfg = self.kb.platforms.get(plat_id)
            if not plat_cfg:
                continue
            bad_terms = {str(t).lower() for t in (plat_cfg.get("degraded_terms") or [])}
            tracks = plat_cfg.get("tracks") or []

            for tr_idx, track in enumerate(tracks):
                track_id = str(track.get("id") or f"track_{tr_idx+1}")
                track_kind = str(track.get("kind") or "native_index")
                is_primary_track = bool(track.get("primary", tr_idx == 0))
                track_method = str(track.get("method") or plat_cfg.get("default_method") or RetrievalMethod.KEYWORD_SEARCH)
                if intent.operation == "hot_rankings":
                    # In hot_rankings mode, run ranking/time-slice/curated tracks and skip redundant keyword-only tracks
                    if tr_idx > 0 and track_method == RetrievalMethod.KEYWORD_SEARCH:
                        continue
                elif intent.depth == "quick" and not is_primary_track:
                    continue

                applicable_facets = [
                    f for f in intent.facets if (not f.platforms or plat_id in f.platforms)
                ]
                if not applicable_facets and intent.facets:
                    applicable_facets = [intent.facets[0]]

                # Ranking/entity tracks only need 1 facet execution rather than per-keyword loop
                if intent.operation == "hot_rankings" or track_method in (RetrievalMethod.RANKING_SCAN, RetrievalMethod.ENTITY_SCAN):
                    applicable_facets = applicable_facets[:1]

                for facet in applicable_facets:
                    terms = self._pick_terms_for_platform(plat_id, plat_cfg, facet, bad_terms)
                    max_terms = 1 if intent.depth == "quick" else (2 if intent.depth == "standard" else 3)
                    if track_method in (RetrievalMethod.RANKING_SCAN, RetrievalMethod.TIME_SLICE, RetrievalMethod.ENTITY_SCAN):
                        terms = terms[:1] or [intent.raw_query]
                    else:
                        terms = terms[:max_terms]

                    for term in terms:
                        for cand in track.get("chain") or []:
                            pid = str(cand["provider_id"])
                            prov = self.kb.providers.get(pid) or {"provider_id": pid, "tier": cand.get("tier", 0)}
                            readiness, _ = self.provider_readiness(prov)
                            if readiness != "READY":
                                continue
                            tier = int(cand.get("tier", prov.get("tier", 0)))
                            gear = int(cand.get("gear", prov.get("gear", 1)))
                            if intent.no_browser and gear in (2, 3):
                                continue

                            endpoint_id = str(cand.get("endpoint_id") or "default")
                            dialect = str(cand.get("dialect") or f"{plat_id}_{endpoint_id}")
                            effective_method = (
                                RetrievalMethod.RANKING_SCAN
                                if intent.operation == "hot_rankings"
                                else track_method
                            )
                            effective_term = "" if intent.operation == "hot_rankings" else term
                            compiled_q, params, creport = self.compile_endpoint_query(
                                platform=plat_id,
                                dialect=dialect,
                                method=effective_method,
                                term=effective_term,
                                constraints=intent.constraints,
                                max_window_days=prov.get("max_window_days") or plat_cfg.get("max_window_days"),
                                now=now,
                                ai_context=ai_context,
                            )
                            params["operation"] = intent.operation
                            lane = "metered" if tier in (2, 3) and gear == 4 else ("browser" if gear in (2, 3) else "fast")
                            route_id = f"{plat_id}:{track_id}:{facet.id}:{term}:{pid}:{endpoint_id}"
                            effective_role = str(plat_cfg.get("default_role") or facet.role)
                            routes.append(
                                CompiledRoute(
                                    route_id=route_id,
                                    platform=plat_id,
                                    provider_id=pid,
                                    endpoint_id=endpoint_id,
                                    track_id=f"{plat_id}:{track_id}:{facet.id}:{term}",
                                    track_kind=track_kind,
                                    gear=gear,
                                    lane=lane,
                                    tier=tier,
                                    method=track_method,
                                    facet_id=facet.id,
                                    evidence_role=effective_role,
                                    term_used=term,
                                    compiled_query=compiled_q,
                                    params=params,
                                    constraint_report=creport,
                                    required_fields=list(plat_cfg.get("required_fields") or ["title", "url"]),
                                )
                            )
        return routes

    @staticmethod
    def _pick_terms_for_platform(
        plat_id: str, plat_cfg: dict[str, Any], facet: QueryFacet, bad_terms: set[str]
    ) -> list[str]:
        pref_lang = str(plat_cfg.get("preferred_language") or "auto")
        candidates: list[str] = []
        if pref_lang == "en":
            candidates = list(facet.terms_en) or list(facet.terms_zh)
        elif pref_lang == "zh":
            candidates = list(facet.terms_zh) or list(facet.terms_en)
        else:
            # Put non-empty primary list first (e.g. English query keeps terms_en ahead of secondary zh aliases)
            if facet.terms_en and (not facet.terms_zh or not re.search(r"[\u4e00-\u9fff]", facet.terms_en[0])):
                # Check if raw query was ASCII vs CJK by inspecting which list has more entries or non-alias lead
                candidates = list(facet.terms_en) + [t for t in facet.terms_zh if t not in facet.terms_en]
                if facet.terms_zh and len(facet.terms_zh) > len(facet.terms_en):
                    candidates = list(facet.terms_zh) + [t for t in facet.terms_en if t not in facet.terms_zh]
            else:
                candidates = list(facet.terms_zh) + [t for t in facet.terms_en if t not in facet.terms_zh]

        filtered: list[str] = []
        for t in candidates:
            t_clean = t.strip()
            if not t_clean:
                continue
            # Platform-specific bad-term skip (e.g. Bilibili's "写总结" -> novel spam)
            if any(bt in t_clean.lower() for bt in bad_terms):
                continue
            filtered.append(t_clean)
        return filtered

    def compile_endpoint_query(
        self,
        platform: str,
        dialect: str,
        method: str,
        term: str,
        constraints: QueryConstraints,
        max_window_days: int | None = None,
        now: datetime | None = None,
        ai_context: bool = False,
    ) -> tuple[str, dict[str, Any], dict[str, str]]:
        """Compile abstract constraints into exact endpoint-native syntax (Codex P0 patch §4.4)."""
        since_date = _since_date_str(constraints.published_within, now=now)
        params: dict[str, Any] = {"limit": constraints.limit_per_platform}
        report: dict[str, str] = {}

        # Window truncation detection (e.g. AIHOT max 7 days when caller asked 30d)
        req_days = 7
        if constraints.published_within and constraints.published_within.endswith("d"):
            req_days = int(constraints.published_within[:-1])
        if max_window_days and req_days > int(max_window_days):
            report["published_within"] = f"approximate_truncated_to_{max_window_days}d"
        elif constraints.published_within:
            report["published_within"] = "post_filter"

        # 1. X Web GraphQL (`OpenCLI` / Browser): uses `min_faves:` and `-filter:replies`
        if dialect == "x_web_graphql":
            word_cnt = len(term.split())
            parts = [f'"{term}"' if word_cnt == 2 and not term.startswith('"') else term]
            if constraints.min_likes:
                parts.append(f"min_faves:{int(constraints.min_likes)}")
                report["min_likes"] = "native"
            if constraints.exclude_replies:
                parts.append("-filter:replies")
                report["exclude_replies"] = "native"
            if constraints.languages and len(constraints.languages) == 1:
                parts.append(f"lang:{constraints.languages[0]}")
                report["languages"] = "native"
            if since_date:
                parts.append(f"since:{since_date}")
                report["published_within"] = "native"
            params["product"] = "live" if constraints.sort == "latest" else "top"
            report["sort"] = "native"
            return " ".join(parts), params, report

        # 2. X Official / v2-compatible API: uses `min_likes:` and `-is:reply` + `start_time`
        if dialect == "x_api_v2":
            word_cnt = len(term.split())
            parts = [f'"{term}"' if word_cnt == 2 and not term.startswith('"') else term]
            if constraints.min_likes:
                parts.append(f"min_likes:{int(constraints.min_likes)}")
                report["min_likes"] = "native"
            if constraints.exclude_replies:
                parts.append("-is:reply")
                report["exclude_replies"] = "native"
            if constraints.languages and len(constraints.languages) == 1:
                parts.append(f"lang:{constraints.languages[0]}")
                report["languages"] = "native"
            if since_date:
                params["start_time"] = f"{since_date}T00:00:00Z"
                report["published_within"] = "native"
            report["sort"] = "native"
            return " ".join(parts), params, report

        # 3. GitHub `gh search repos`: avoids fragile multi-OR strings; uses created:>DATE & updated:>DATE
        if dialect == "github_gh_cli":
            params["sort"] = "stars" if constraints.sort == "popular" else "updated"
            report["sort"] = "native"
            if since_date and method in (RetrievalMethod.TIME_SLICE, RetrievalMethod.RANKING_SCAN):
                params["created"] = f">{since_date}"
                params["filter_keyword"] = term
                report["published_within"] = "native"
                if constraints.min_stars:
                    params["stars"] = f">={int(constraints.min_stars)}"
                    report["min_stars"] = "native"
                return "", params, report
            q_clean = re.sub(r"\bOR\b", " ", term).strip()
            if since_date:
                params["updated"] = f">{since_date}"
                report["published_within"] = "approximate"
            if constraints.min_stars:
                params["stars"] = f">={int(constraints.min_stars)}"
                report["min_stars"] = "native"
            return q_clean, params, report

        # 4. Hacker News: Algolia date-bounded search OR OpenCLI ranking scan + post_filter
        if dialect == "hn_algolia":
            if since_date:
                dt = datetime.strptime(since_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                params["numericFilters"] = f"created_at_i>{int(dt.timestamp())}"
                report["published_within"] = "native"
            params["endpoint"] = "search_by_date" if constraints.sort == "latest" else "search"
            report["sort"] = "native"
            return term, params, report

        if dialect == "hn_ranking_scan":
            params["feeds"] = ["top", "best", "show"]
            params["filter_keyword"] = term
            report["published_within"] = "post_filter"
            report["sort"] = "approximate"
            return term, params, report

        # 5. Exa Semantic Search with optional domain scoping
        if dialect == "exa_site_x":
            report["published_within"] = "post_filter"
            return f"site:x.com {term}", params, report

        if dialect == "exa_site_wechat":
            report["published_within"] = "post_filter"
            return f"site:mp.weixin.qq.com {term}", params, report

        if dialect == "exa_site_reddit":
            report["published_within"] = "post_filter"
            return f"site:reddit.com {term}", params, report

        if dialect == "exa_site_zhihu":
            report["published_within"] = "post_filter"
            return f"site:zhihu.com {term}", params, report

        if dialect == "exa_site_xiaoyuzhou":
            report["published_within"] = "post_filter"
            return f"site:xiaoyuzhoufm.com {term}", params, report

        # 6. Tavily structured domain params (never raw `site:` when include_domains exists)
        if dialect == "tavily_api":
            if platform != "web_global":
                dom_map = {
                    "x": ["x.com"],
                    "wechat_mp": ["mp.weixin.qq.com"],
                    "xiaohongshu": ["xiaohongshu.com"],
                    "zhihu": ["zhihu.com"],
                    "reddit": ["reddit.com"],
                    "youtube": ["youtube.com"],
                }
                if platform in dom_map:
                    params["include_domains"] = dom_map[platform]
            if constraints.published_within in ("24h", "1d"):
                params["time_range"] = "day"
                report["published_within"] = "native"
            elif constraints.published_within == "7d":
                params["time_range"] = "week"
                report["published_within"] = "native"
            elif constraints.published_within == "30d":
                params["time_range"] = "month"
                report["published_within"] = "native"
            return term, params, report

        # 7. AIHOT OpenAPI v1
        if dialect == "aihot_openapi":
            params["window"] = "24h" if constraints.published_within in ("24h", "1d") else "7d"
            params["mode"] = "all"
            if req_days <= 7:
                report["published_within"] = "native"
            return term, params, report

        # 8. YouTube yt-dlp / web search filter (`sp=` encodes upload_date + sort_by=view_count)
        if dialect == "youtube_ytdlp_weekly":
            if constraints.published_within in ("24h", "1d"):
                params["sp"] = "CAMSBAgCEAE%3D"  # today, sorted by view count
            elif constraints.published_within == "30d":
                params["sp"] = "CAMSBAgEEAE%3D"  # this month, sorted by view count
            else:
                params["sp"] = "CAMSAggD"  # this week, sorted by view count
            report["published_within"] = "native"
            report["sort"] = "native"
            return term, params, report

        # 9. Reddit / V2EX / Tophub / DailyHot / WeChat Channels / Podcasts
        if dialect == "reddit_search":
            params["time"] = "day" if constraints.published_within in ("24h", "1d") else ("month" if constraints.published_within == "30d" else "week")
            params["sort"] = "new" if constraints.sort == "latest" else "top"
            report["published_within"] = "native"
            report["sort"] = "native"
            return term, params, report

        if dialect in ("v2ex_public", "tophub_board", "dailyhot_board"):
            params["filter_keyword"] = term
            report["published_within"] = "post_filter"
            return term, params, report

        if dialect in ("zhihu_short", "weibo_short", "xiaoyuzhou_material", "wechat_channels_search"):
            report["published_within"] = "post_filter"
            return term, params, report

        # 9. Chinese short-query social platforms (Xiaohongshu, Douyin, Bilibili, Sogou WeChat)
        if dialect in ("xhs_short", "douyin_short", "bilibili_cli", "wechat_sogou"):
            short_q = term
            if (
                ai_context
                and short_q
                and dialect in ("xhs_short", "douyin_short", "bilibili_cli")
                and not _AI_CONTEXT_RE.search(short_q)
            ):
                short_q = f"AI {short_q}"
            if dialect == "xhs_short":
                pw = str(constraints.published_within or "").strip().lower()
                if pw in ("24h", "1d"):
                    params["xhs_time_filter"] = "一天内"
                    report["published_within"] = "native"
                elif pw.endswith("d") and pw[:-1].isdigit():
                    days_n = int(pw[:-1])
                    if days_n <= 1:
                        params["xhs_time_filter"] = "一天内"
                        report["published_within"] = "native"
                    elif days_n <= 7:
                        params["xhs_time_filter"] = "一周内"
                        report["published_within"] = "native" if days_n == 7 else "approximate"
                    elif days_n <= 180:
                        params["xhs_time_filter"] = "半年内"
                        report["published_within"] = "post_filter"
                if constraints.sort == "latest" and "xhs_time_filter" not in params:
                    params["xhs_sort_filter"] = "最新"
                    report["sort"] = "native"
            if constraints.min_likes:
                report["min_likes"] = "post_filter"
            if constraints.min_reads:
                report["min_reads"] = "unsupported" if dialect == "wechat_sogou" else "post_filter"
            return short_q, params, report

        return term, params, report
