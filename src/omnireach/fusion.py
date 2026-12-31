"""M6: Four-Layer Evidence Fusion, Provenance Lineage, Platform Signal Calibration, and Assessment."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from omnireach.hygiene import extract_origin_id
from omnireach.models import (
    AssessmentVector,
    CalibratedSignal,
    EvidenceGrade,
    EvidenceItem,
    EvidenceRole,
    PlatformCoverageEntry,
    QueryIR,
)

GRADE_RANK = {
    EvidenceGrade.SNIPPET: 1,
    EvidenceGrade.RANKING_ENTRY: 2,
    EvidenceGrade.PROVIDER_DIGEST: 3,
    EvidenceGrade.CURATED_DIGEST: 3,
    EvidenceGrade.PLATFORM_META: 4,
    EvidenceGrade.VERIFIED_BODY: 5,
}

SPAM_REPO_PATTERNS = re.compile(
    r"iptv[_-]?player|github-copilot-app|ai--?manus|free-chatgpt-pro|crack|keygen|activator",
    re.I,
)


def _char_ngrams(text: str, n: int = 3) -> set[str]:
    cleaned = re.sub(r"[\s\W_]+", "", text.lower())
    if len(cleaned) <= n:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + n] for i in range(len(cleaned) - n + 1)}


def title_jaccard(a: str, b: str) -> float:
    sa, sb = _char_ngrams(a), _char_ngrams(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


def compute_age_bucket(published_at: str | None, now: datetime | None = None) -> str:
    if not published_at:
        return "unknown"
    ref = now or datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    except ValueError:
        return "unknown"
    days = max(0.0, (ref - dt).total_seconds() / 86400.0)
    if days <= 1.2:
        return "24h"
    if days <= 7.5:
        return "7d"
    if days <= 31.0:
        return "30d"
    if days <= 92.0:
        return "90d"
    return "evergreen"


class EvidenceFusionEngine:
    """Implements the 4-Layer Evidence Fusion Architecture (Codex P0 patch §5.4–5.7):

    Layer 1: Max-Variant RRF per index (prevents synonym ballot-stuffing)
    Layer 2: Content Identity & Provenance Lineage (origin_id != provider_id, actor dedup)
    Layer 3: Platform-Specific Signal Calibration (Bilibili view/fan + low-fan guard, XHS/X author median + low-baseline guard, Douyin/WeChat density, GitHub spam-clone cluster guard)
    Layer 4: Multi-Dimensional AssessmentVector & Required-Coverage Denominator Anti-False-Blue-Ocean Gate
    """

    def fuse_and_assess(
        self,
        items: list[EvidenceItem],
        coverage_ledger: dict[str, PlatformCoverageEntry],
        intent: QueryIR,
        min_required_coverage_ratio: float = 0.8,
        entity_baselines: dict[str, tuple[float, int]] | None = None,
        now: datetime | None = None,
    ) -> tuple[list[EvidenceItem], AssessmentVector, dict[str, Any]]:
        baselines = entity_baselines or {}
        raw_count = len(items)
        raw_bytes = sum(len(it.title) + len(it.excerpt) + len(it.body or "") for it in items)

        # Layer 2A: Identity & Provenance Merge (by origin_id, then same-platform high title similarity)
        merged = self._merge_provenance(items)

        # Layer 3A: GitHub clone/spam cluster & social matrix-spam integrity checks BEFORE scoring
        self._detect_github_clone_clusters(merged)
        self._detect_social_matrix_spam(merged)

        # Layer 1: Max-Variant RRF per distinct discovery index
        for it in merged:
            rrf = 0.0
            for _idx_key, best_rank in it.matched_variants.items():
                rrf += 1.0 / (60.0 + float(best_rank))
            # Demote suspected spam/clone clusters so they never dominate top slots
            if "suspected_clone_cluster" in it.integrity_flags or "suspected_spam_template" in it.integrity_flags:
                rrf *= 0.15
            it.retrieval_rrf_score = round(rrf, 6)

        # Layer 3B: Platform-Specific Signal Calibration + Platform Summary Densities
        plat_summaries = self._calibrate_platform_signals(merged, baselines, now=now)
        for plat_id, summary in plat_summaries.items():
            if plat_id in coverage_ledger:
                coverage_ledger[plat_id].platform_metrics_summary = summary

        # Sort items: calibrated high-confidence signals + Max-Variant RRF, while keeping spam at bottom
        merged.sort(key=self._item_sort_key, reverse=True)

        # Token budget trimming (keep rich detail on top items, compact tail references)
        trimmed, est_tokens = self._apply_token_budget(merged, intent.token_budget)

        # Layer 4: Multi-Dimensional Assessment & Required-Coverage Gate
        assessment = self._compute_assessment(
            trimmed, coverage_ledger, intent, min_required_coverage_ratio
        )

        compact_bytes = sum(len(it.title) + len(it.excerpt) + len(it.body or "") for it in trimmed)
        hygiene_stats = {
            "raw_items_count": raw_count,
            "deduped_origins_count": len(trimmed),
            "raw_chars": raw_bytes,
            "compact_chars": compact_bytes,
            "estimated_tokens": est_tokens,
            "token_budget": intent.token_budget,
        }
        return trimmed, assessment, hygiene_stats

    def _merge_provenance(self, items: list[EvidenceItem]) -> list[EvidenceItem]:
        by_origin: dict[str, EvidenceItem] = {}
        ordered: list[EvidenceItem] = []
        # Dual prefix/suffix signature buckets guarantee O(N) dedup even on thousands of near-equal-length URLs
        prefix_buckets: dict[tuple[str, str], list[tuple[EvidenceItem, set[str]]]] = {}
        suffix_buckets: dict[tuple[str, str], list[tuple[EvidenceItem, set[str]]]] = {}

        for it in items:
            if not it.origin_id:
                it.origin_id = extract_origin_id(it.platform, it.canonical_url, it.item_id)
            if not it.actor_id:
                actor_raw = it.author.get("handle") or it.author.get("id") or it.author.get("name")
                if actor_raw:
                    it.actor_id = f"{it.platform}:{str(actor_raw).strip().lower()}"

            target: EvidenceItem | None = by_origin.get(it.origin_id) if it.origin_id else None
            it_ngrams: set[str] | None = None
            norm_title = re.sub(r"[\s\W_]+", "", it.title.lower()) if it.title else ""
            p_key = (it.platform, norm_title[:6]) if len(norm_title) >= 4 else None
            s_key = (it.platform, norm_title[-6:]) if len(norm_title) >= 4 else None

            if target is None and p_key and s_key:
                candidates: list[tuple[EvidenceItem, set[str]]] = []
                seen_ids: set[int] = set()
                for bucket in (prefix_buckets.get(p_key, ())[-20:], suffix_buckets.get(s_key, ())[-20:]):
                    for pair in bucket:
                        pid_obj = id(pair[0])
                        if pid_obj not in seen_ids:
                            seen_ids.add(pid_obj)
                            candidates.append(pair)
                if candidates:
                    it_ngrams = _char_ngrams(it.title)
                    it_len = len(it_ngrams)
                    has_native_id = bool(it.origin_id and not it.origin_id.startswith("url:"))
                    if it_len > 0:
                        for existing, ex_ngrams in candidates:
                            if existing.actor_id and it.actor_id and existing.actor_id != it.actor_id:
                                continue
                            ex_has_native = bool(existing.origin_id and not existing.origin_id.startswith("url:"))
                            if has_native_id and ex_has_native and existing.origin_id != it.origin_id:
                                continue
                            ex_len = len(ex_ngrams)
                            if ex_len == 0:
                                continue
                            lo, hi = (it_len, ex_len) if it_len <= ex_len else (ex_len, it_len)
                            if lo < 0.88 * hi:
                                continue
                            inter = len(it_ngrams & ex_ngrams)
                            if inter / float(it_len + ex_len - inter) >= 0.88:
                                target = existing
                                break

            if target is None:
                if it.origin_id:
                    by_origin[it.origin_id] = it
                ordered.append(it)
                if p_key and s_key:
                    if it_ngrams is None:
                        it_ngrams = _char_ngrams(it.title)
                    entry = (it, it_ngrams)
                    prefix_buckets.setdefault(p_key, []).append(entry)
                    suffix_buckets.setdefault(s_key, []).append(entry)
            else:
                self._enrich_into(target, it)
        return ordered

    @staticmethod
    def _enrich_into(dst: EvidenceItem, src: EvidenceItem) -> None:
        for p in src.discovered_by_providers:
            if p not in dst.discovered_by_providers:
                dst.discovered_by_providers.append(p)
        for idx in src.discovered_by_indexes:
            if idx not in dst.discovered_by_indexes:
                dst.discovered_by_indexes.append(idx)
        for tr in src.matched_tracks:
            if tr not in dst.matched_tracks:
                dst.matched_tracks.append(tr)
        for fc in src.matched_facets:
            if fc not in dst.matched_facets:
                dst.matched_facets.append(fc)
        for idx_key, rnk in src.matched_variants.items():
            if idx_key not in dst.matched_variants or rnk < dst.matched_variants[idx_key]:
                dst.matched_variants[idx_key] = rnk

        # Upgrade evidence grade & preserve longer verified body/excerpt
        if GRADE_RANK.get(src.evidence_grade, 0) > GRADE_RANK.get(dst.evidence_grade, 0):
            dst.evidence_grade = src.evidence_grade
        if src.body and (not dst.body or len(src.body) > len(dst.body)):
            dst.body = src.body
        if len(src.excerpt) > len(dst.excerpt):
            dst.excerpt = src.excerpt
        if not dst.fetch_url and src.fetch_url:
            dst.fetch_url = src.fetch_url
        if not dst.published_at and src.published_at:
            dst.published_at = src.published_at
        if not dst.actor_id and src.actor_id:
            dst.actor_id = src.actor_id

        # Field-level metric enrichment (non-None overwrites None; never overwrite real number with None)
        for mk, mv in src.metrics.items():
            if mv is not None and (dst.metrics.get(mk) is None or mv > (dst.metrics.get(mk) or 0)):
                dst.metrics[mk] = mv
        for ak, av in src.author.items():
            if av is not None and dst.author.get(ak) is None:
                dst.author[ak] = av

        existing_obs = {(o.source_provider, o.kind, o.label) for o in dst.observations}
        for o in src.observations:
            if (o.source_provider, o.kind, o.label) not in existing_obs:
                dst.observations.append(o)
        existing_cmts = {c.text for c in dst.top_comments}
        for c in src.top_comments:
            if c.text and c.text not in existing_cmts:
                dst.top_comments.append(c)

    @staticmethod
    def _detect_github_clone_clusters(items: list[EvidenceItem]) -> None:
        gh_items = [it for it in items if it.platform == "github"]
        if not gh_items:
            return
        repo_name_counts: Counter[str] = Counter()
        desc_counts: Counter[str] = Counter()
        for it in gh_items:
            repo_short = it.title.split("/")[-1].lower()
            repo_norm = re.sub(r"[-_.\d]+$", "", repo_short)
            if repo_norm:
                repo_name_counts[repo_norm] += 1
            desc_norm = re.sub(r"\s+", " ", it.excerpt.lower().strip())[:80]
            if len(desc_norm) >= 16:
                desc_counts[desc_norm] += 1

        for it in gh_items:
            repo_short = it.title.split("/")[-1].lower()
            repo_norm = re.sub(r"[-_.\d]+$", "", repo_short)
            desc_norm = re.sub(r"\s+", " ", it.excerpt.lower().strip())[:80]
            if SPAM_REPO_PATTERNS.search(it.title) or SPAM_REPO_PATTERNS.search(it.excerpt):
                it.integrity_flags.append("suspected_spam_template")
            if (repo_norm and repo_name_counts[repo_norm] >= 2) or (len(desc_norm) >= 16 and desc_counts[desc_norm] >= 2):
                it.integrity_flags.append("suspected_clone_cluster")

    @staticmethod
    def _detect_social_matrix_spam(items: list[EvidenceItem]) -> None:
        """Flag coordinated copy-paste matrix spam & synthetic engagement anomalies on social feeds."""
        social_plats = ("bilibili", "xiaohongshu", "douyin")
        title_actors: dict[tuple[str, str], set[str]] = {}
        for it in items:
            if it.platform not in social_plats:
                continue
            norm_t = re.sub(r"[\s\W_]+", "", (it.title or "").lower())
            if len(norm_t) >= 16:
                actor_key = it.actor_id or str(it.author.get("name") or it.origin_id)
                title_actors.setdefault((it.platform, norm_t), set()).add(actor_key)

        for it in items:
            if it.platform not in social_plats:
                continue
            norm_t = re.sub(r"[\s\W_]+", "", (it.title or "").lower())
            if len(norm_t) >= 16 and len(title_actors.get((it.platform, norm_t), ())) >= 3:
                if "suspected_matrix_spam" not in it.integrity_flags:
                    it.integrity_flags.append("suspected_matrix_spam")
            if it.platform == "bilibili":
                views = it.metrics.get("views")
                likes = it.metrics.get("likes")
                saves = it.metrics.get("saves")
                if (
                    views is not None
                    and views >= 100
                    and likes is not None
                    and saves is not None
                    and (likes / float(views)) >= 0.55
                    and (saves / float(views)) >= 0.55
                ):
                    if "suspected_engagement_anomaly" not in it.integrity_flags:
                        it.integrity_flags.append("suspected_engagement_anomaly")

    def _calibrate_platform_signals(
        self,
        items: list[EvidenceItem],
        baselines: dict[str, tuple[float, int]],
        now: datetime | None = None,
    ) -> dict[str, dict[str, Any]]:
        summaries: dict[str, dict[str, Any]] = {}
        by_plat: dict[str, list[EvidenceItem]] = {}
        for it in items:
            by_plat.setdefault(it.platform, []).append(it)

        for plat, p_items in by_plat.items():
            distinct_actors = {it.actor_id for it in p_items if it.actor_id}
            if plat == "bilibili":
                for it in p_items:
                    age_b = compute_age_bucket(it.published_at, now=now)
                    views = it.metrics.get("views")
                    fans = it.author.get("followers")
                    flags: list[str] = []
                    if views is not None and fans is not None and fans > 0:
                        ratio = round(views / float(fans), 2)
                        b_qual = "high" if fans >= 1000 else ("medium" if fans >= 100 else "low")
                        if fans < 100:
                            flags.append("low_follower_denominator")
                        if age_b in ("90d", "evergreen"):
                            flags.append("evergreen_long_tail")
                        it.calibrated_signal = CalibratedSignal(
                            metric_kind="view_fan_ratio",
                            value=ratio,
                            baseline_median=float(fans),
                            baseline_quality=b_qual,
                            age_bucket=age_b,
                            risk_flags=flags,
                        )
                    else:
                        it.calibrated_signal = CalibratedSignal(
                            metric_kind="view_fan_ratio",
                            value=None,
                            baseline_quality="unavailable",
                            age_bucket=age_b,
                        )

            elif plat in ("xiaohongshu", "x"):
                for it in p_items:
                    age_b = compute_age_bucket(it.published_at, now=now)
                    likes = it.metrics.get("likes")
                    fans = it.author.get("followers")
                    base_tuple = baselines.get(it.actor_id) if it.actor_id else None
                    if likes is not None and base_tuple is not None:
                        med, sample_n = base_tuple
                        if sample_n >= 5 and med > 0:
                            ratio = round(likes / float(med), 2)
                            flags = []
                            b_qual = "high" if med >= 30 else ("medium" if med >= 10 else "low")
                            if med < 10:
                                flags.append("low_baseline_median")
                            if fans is not None and fans < 100:
                                flags.append("low_follower_denominator")
                            if age_b in ("90d", "evergreen"):
                                flags.append("evergreen_long_tail")
                            it.calibrated_signal = CalibratedSignal(
                                metric_kind="author_median_ratio",
                                value=ratio,
                                baseline_median=med,
                                baseline_sample_size=sample_n,
                                baseline_quality=b_qual,
                                age_bucket=age_b,
                                risk_flags=flags,
                            )
                            continue
                    # Fallback to verified like/follower ratio if author profile was enriched with followers
                    if plat == "xiaohongshu" and likes is not None and fans is not None and fans > 0:
                        ratio = round(likes / float(fans), 2)
                        flags = []
                        b_qual = "high" if fans >= 1000 else ("medium" if fans >= 100 else "low")
                        if fans < 100:
                            flags.append("low_follower_denominator")
                        if age_b in ("90d", "evergreen"):
                            flags.append("evergreen_long_tail")
                        it.calibrated_signal = CalibratedSignal(
                            metric_kind="like_fan_ratio",
                            value=ratio,
                            baseline_median=float(fans),
                            baseline_quality=b_qual,
                            age_bucket=age_b,
                            risk_flags=flags,
                        )
                        continue
                    # Baseline missing or 0 -> strictly None (never fake likes/1 ratio!)
                    it.calibrated_signal = CalibratedSignal(
                        metric_kind="author_median_ratio",
                        value=None,
                        baseline_median=base_tuple[0] if base_tuple else None,
                        baseline_sample_size=base_tuple[1] if base_tuple else None,
                        baseline_quality="unavailable",
                        age_bucket=age_b,
                    )

            elif plat == "douyin":
                # Douyin search lacks follower baseline unless `--enrich-authors` audited video pages
                high_like_items = [it for it in p_items if (it.metrics.get("likes") or 0) >= 1000]
                high_actors = {it.actor_id for it in high_like_items if it.actor_id}
                enriched_cnt = sum(1 for it in p_items if (it.author.get("followers") or 0) > 0)
                summaries[plat] = {
                    "metric_kind": "same_term_actor_density",
                    "high_like_posts_count": len(high_like_items),
                    "observed_distinct_author_names": len(high_actors) if high_actors else None,
                    "enriched_authors_count": enriched_cnt,
                    "note": (
                        f"Enriched {enriched_cnt} Douyin items with verified follower counts (like_fan_ratio active)"
                        if enriched_cnt > 0
                        else "Author follower baseline unavailable on Douyin search; personal outlier_ratio disabled"
                    ),
                }
                for it in p_items:
                    age_b = compute_age_bucket(it.published_at, now=now)
                    likes = it.metrics.get("likes")
                    fans = it.author.get("followers")
                    if likes is not None and fans is not None and fans > 0:
                        ratio = round(likes / float(fans), 2)
                        flags = []
                        b_qual = "high" if fans >= 1000 else ("medium" if fans >= 100 else "low")
                        if fans < 100:
                            flags.append("low_follower_denominator")
                        if age_b in ("90d", "evergreen"):
                            flags.append("evergreen_long_tail")
                        it.calibrated_signal = CalibratedSignal(
                            metric_kind="like_fan_ratio",
                            value=ratio,
                            baseline_median=float(fans),
                            baseline_quality=b_qual,
                            age_bucket=age_b,
                            risk_flags=flags,
                        )
                    else:
                        it.calibrated_signal = CalibratedSignal(
                            metric_kind="same_term_actor_density",
                            value=None,
                            baseline_quality="unavailable",
                            age_bucket=age_b,
                        )

            elif plat == "wechat_mp":
                # Public WeChat search has no read count -> measure weekly distinct publisher supply density!
                recent_7d = [it for it in p_items if compute_age_bucket(it.published_at, now=now) in ("24h", "7d")]
                recent_pubs = {it.actor_id for it in recent_7d if it.actor_id}
                summaries[plat] = {
                    "metric_kind": "weekly_publisher_density",
                    "total_matched_articles": len(p_items),
                    "weekly_distinct_publishers": len(recent_pubs) if recent_pubs else len(recent_7d),
                    "public_read_count_available": any(it.metrics.get("reads") is not None for it in p_items),
                }
                for it in p_items:
                    it.calibrated_signal = CalibratedSignal(
                        metric_kind="weekly_publisher_density",
                        value=float(len(recent_pubs)) if recent_pubs else None,
                        baseline_quality="medium" if recent_pubs else "unavailable",
                        age_bucket=compute_age_bucket(it.published_at, now=now),
                    )

            elif plat == "youtube":
                max_views = max((it.metrics.get("views") or 0 for it in p_items), default=0)
                summaries[plat] = {
                    "metric_kind": "view_sub_ratio_or_views",
                    "matched_videos": len(p_items),
                    "distinct_channels": len(distinct_actors),
                    "max_views": max_views,
                }
                for it in p_items:
                    age_b = compute_age_bucket(it.published_at, now=now)
                    views = it.metrics.get("views")
                    subs = it.author.get("followers")
                    if views is not None and subs is not None and subs > 0:
                        ratio = round(views / float(subs), 2)
                        flags = ["low_follower_denominator"] if subs < 100 else []
                        b_qual = "high" if subs >= 1000 else ("medium" if subs >= 100 else "low")
                        it.calibrated_signal = CalibratedSignal(
                            metric_kind="view_sub_ratio",
                            value=ratio,
                            baseline_median=float(subs),
                            baseline_quality=b_qual,
                            age_bucket=age_b,
                            risk_flags=flags,
                        )
                    else:
                        it.calibrated_signal = CalibratedSignal(
                            metric_kind="view_sub_ratio",
                            value=None,
                            baseline_quality="unavailable",
                            age_bucket=age_b,
                        )

            else:
                summaries[plat] = {
                    "matched_items": len(p_items),
                    "distinct_actors": len(distinct_actors),
                }
        return summaries

    @staticmethod
    def _item_sort_key(it: EvidenceItem) -> tuple[float, float, int]:
        spam_penalty = -1.0 if it.integrity_flags else 0.0
        cal_boost = 0.0
        if it.calibrated_signal and it.calibrated_signal.value is not None:
            weight = 1.0 if it.calibrated_signal.baseline_quality == "high" else (0.6 if it.calibrated_signal.baseline_quality == "medium" else 0.2)
            if "evergreen_long_tail" in it.calibrated_signal.risk_flags:
                weight *= 0.4
            cal_boost = min(10.0, it.calibrated_signal.value) * 0.005 * weight
        obs_boost = 0.004 * len(it.observations)
        return (spam_penalty, it.retrieval_rrf_score + cal_boost + obs_boost, GRADE_RANK.get(it.evidence_grade, 1))

    @staticmethod
    def _apply_token_budget(items: list[EvidenceItem], token_budget: int) -> tuple[list[EvidenceItem], int]:
        # Strict token budget guard (~1 token per 2.2 chars mixed CJK/ASCII); dynamically trims bulky bodies
        effective_budget = max(500, int(token_budget))
        used_tokens = 250  # envelope header overhead
        kept: list[EvidenceItem] = []
        for idx, it in enumerate(items):
            if idx >= 12:
                it.body = None
                it.excerpt = it.excerpt[:100]
                it.top_comments = it.top_comments[:1]

            def _calc_tokens(item: EvidenceItem) -> int:
                chars = (
                    len(item.title)
                    + len(item.excerpt)
                    + len(item.body or "")
                    + sum(len(c.text) for c in item.top_comments)
                    + 120
                )
                return max(25, int(chars / 2.2))

            item_toks = _calc_tokens(it)
            # If a single item's body overflows the remaining budget, shed body/comments first
            if used_tokens + item_toks > effective_budget:
                it.body = None
                it.excerpt = it.excerpt[:180]
                it.top_comments = it.top_comments[:1]
                item_toks = _calc_tokens(it)
            if used_tokens + item_toks > effective_budget:
                if len(kept) >= 1:
                    break
                # Always keep at least 1 ultra-compact item within budget
                it.excerpt = it.excerpt[:80]
                it.top_comments = []
                item_toks = min(_calc_tokens(it), max(25, effective_budget - used_tokens))
            used_tokens += item_toks
            kept.append(it)
        return kept, used_tokens

    def _compute_assessment(
        self,
        items: list[EvidenceItem],
        coverage_ledger: dict[str, PlatformCoverageEntry],
        intent: QueryIR,
        min_required_ratio: float,
    ) -> AssessmentVector:
        req_entries = [e for e in coverage_ledger.values() if e.required]
        req_total = len(req_entries)
        req_done = sum(1 for e in req_entries if e.status in ("online_hit", "online_zero", "degraded_hit"))
        req_ratio = round(req_done / float(req_total), 3) if req_total > 0 else 1.0

        valid_items = [it for it in items if not it.integrity_flags]
        # Exclude pure MATERIAL items (like podcasts) from demand scoring!
        signal_items = [it for it in valid_items if it.evidence_role != EvidenceRole.MATERIAL]

        origins = {it.origin_id for it in signal_items if it.origin_id}
        actors = {it.actor_id for it in signal_items if it.actor_id}

        overseas_plats = {"x", "github", "hn", "youtube", "reddit", "web_global"}
        cn_plats = {"wechat_mp", "xiaohongshu", "bilibili", "douyin", "zhihu", "weibo"}

        overseas_actors = {
            it.actor_id
            for it in signal_items
            if it.platform in overseas_plats and it.actor_id and it.language != "zh"
        }
        cn_hits = [it for it in signal_items if it.platform in cn_plats]

        # Demand signals: DEMAND-role items + high-outlier posts + question/pain comments
        question_cmts = [c for it in signal_items for c in it.top_comments if c.is_question]
        high_outliers = [
            it
            for it in signal_items
            if it.calibrated_signal
            and it.calibrated_signal.value is not None
            and it.calibrated_signal.value >= 3.0
            and it.calibrated_signal.baseline_quality in ("high", "medium")
        ]
        demand_raw = min(1.0, 0.12 * len([i for i in signal_items if i.evidence_role == EvidenceRole.DEMAND]) + 0.2 * len(high_outliers) + 0.1 * len(question_cmts))
        supply_items = [it for it in signal_items if it.evidence_role == EvidenceRole.SUPPLY or it.platform == "wechat_mp"]
        supply_raw = min(1.0, len(supply_items) / 12.0)
        contradictions = len([it for it in valid_items if it.evidence_role == EvidenceRole.COUNTER])

        # Extract bounded 2nd-round candidate expansion terms from question comments
        exp_terms: list[str] = []
        for c in question_cmts[:5]:
            if len(c.text) >= 4 and c.text[:24] not in exp_terms:
                exp_terms.append(c.text[:24])

        reasons: list[str] = []
        # Strict Required-Coverage Denominator Anti-False-Blue-Ocean Gate (Codex P0 patch §5.7)
        cn_required = [e for p, e in coverage_ledger.items() if p in cn_plats and e.required]
        cn_completed = [e for e in cn_required if e.status in ("online_hit", "online_zero", "degraded_hit")]

        if req_ratio < min_required_ratio:
            status = "insufficient_evidence"
            missing_names = [e.platform for e in req_entries if e.status not in ("online_hit", "online_zero", "degraded_hit")]
            reasons.append(
                f"Required coverage ratio {req_done}/{req_total} ({req_ratio:.0%}) is below threshold {min_required_ratio:.0%}; missing: {', '.join(missing_names)}"
            )
        elif (
            intent.profile == "creator-topic"
            and cn_required
            and len(cn_completed) == len(cn_required)
            and len(overseas_actors) >= 3
            and len(cn_hits) <= 1
        ):
            status = "blue_ocean_candidate"
            reasons.append(
                f"Overseas resonance confirmed across {len(overseas_actors)} independent actors while all {len(cn_required)} required Chinese channels are online with {len(cn_hits)} hits"
            )
        elif intent.profile == "investor-pulse" and contradictions >= 2 and len(origins) >= 4:
            status = "contested_signals"
            reasons.append(
                f"Found {len(origins)} independent origins alongside {contradictions} counter/risk signals — weigh bull vs bear evidence carefully"
            )
        elif intent.profile == "product-intel" and (contradictions >= 2 or len([c for it in signal_items for c in it.top_comments if "pain_complaint" in c.pain_tags or "pricing_concern" in c.pain_tags]) >= 3):
            status = "high_friction_opportunity"
            reasons.append(
                f"Detected concentrated user complaints/alternatives ({contradictions} counter signals across {len(actors)} actors) — actionable product gap"
            )
        elif intent.profile == "creator-topic" and supply_raw >= 0.75:
            status = "red_ocean_saturated"
            reasons.append(f"High existing supply density ({len(supply_items)} matched supply items across target channels)")
        elif not valid_items:
            status = "insufficient_evidence"
            reasons.append("Zero verified signal items matched across completed channels")
        else:
            status = "supported"
            reasons.append(
                f"Collected {len(origins)} independent origins across {len(actors)} distinct actors ({req_done}/{req_total} required channels verified)"
            )

        return AssessmentVector(
            relevance=round(min(1.0, len(valid_items) / 10.0), 2),
            demand_strength=round(demand_raw, 2),
            supply_density=round(supply_raw, 2),
            trend_strength=round(min(1.0, (len(high_outliers) * 0.25) + (len(origins) * 0.05)), 2),
            independent_origins=len(origins),
            independent_actors=len(actors),
            overseas_independent_actors=len(overseas_actors),
            chinese_verified_hits=len(cn_hits),
            required_coverage_required=req_total,
            required_coverage_completed=req_done,
            required_coverage_ratio=req_ratio,
            contradiction_count=contradictions,
            conclusion_status=status,
            conclusion_reasons=reasons,
            discovered_expansion_terms=exp_terms,
        )
