"""M2: Research & Query Planner — expands intent via profiles & 8-relation lexicons and locks coverage denominators."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from omnireach.models import EvidenceRole, QueryConstraints, QueryFacet, QueryIR
from omnireach.yaml_lite import load_file


def _contains_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


class KnowledgeBase:
    """Loads the 4 versioned declarative knowledge assets: profiles, lexicons, platforms, providers."""

    def __init__(self, knowledge_root: str | Path | None = None, user_config_dir: str | Path | None = None):
        pkg_root = Path(__file__).resolve().parent.parent.parent / "knowledge"
        self.root = Path(knowledge_root) if knowledge_root else pkg_root
        self.user_dir = Path(user_config_dir or Path.home() / ".config" / "omnireach")
        self.profiles: dict[str, dict[str, Any]] = {}
        self.lexicons: list[dict[str, Any]] = []
        self.platforms: dict[str, dict[str, Any]] = {}
        self.providers: dict[str, dict[str, Any]] = {}
        self.reload()

    def reload(self) -> None:
        self.profiles = self._load_dir_map(self.root / "profiles", key_field="id")
        self.platforms = self._load_dir_map(self.root / "platforms", key_field="platform")
        self.providers = self._load_dir_map(self.root / "providers", key_field="provider_id")
        # Overlay user custom providers from ~/.config/omnireach/providers.d/
        user_prov_dir = self.user_dir / "providers.d"
        if user_prov_dir.is_dir():
            self.providers.update(self._load_dir_map(user_prov_dir, key_field="provider_id"))
        self.lexicons = []
        lex_dir = self.root / "lexicons"
        if lex_dir.is_dir():
            for p in sorted(lex_dir.glob("*.yaml")):
                doc = load_file(p)
                if isinstance(doc, dict) and isinstance(doc.get("concepts"), list):
                    self.lexicons.extend(doc["concepts"])

    @staticmethod
    def _load_dir_map(folder: Path, key_field: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        if not folder.is_dir():
            return out
        for p in sorted(folder.glob("*.yaml")):
            doc = load_file(p)
            if isinstance(doc, dict):
                k = str(doc.get(key_field) or p.stem)
                out[k] = doc
        return out


def deterministic_rotate(words: list[str], rotate_n: int, seed_ordinal: int | None = None) -> list[str]:
    if rotate_n <= 0 or rotate_n >= len(words):
        return list(words)
    ord_day = seed_ordinal if seed_ordinal is not None else datetime.now().toordinal()
    start = (ord_day * rotate_n) % len(words)
    doubled = list(words) * 2
    return doubled[start : start + rotate_n]


class QueryPlanner:
    """Expands simple queries or multi-facet QueryIR using Profile methodology & 8-relation Lexicons."""

    def __init__(self, kb: KnowledgeBase):
        self.kb = kb

    def prepare_intent(self, intent: QueryIR, query_en_override: str | None = None) -> tuple[QueryIR, dict[str, Any]]:
        profile_cfg = self.kb.profiles.get(intent.profile) or self.kb.profiles.get("creator-topic") or {}

        # Resolve target platforms & fixed denominator required_platforms BEFORE routing
        if not intent.platforms:
            intent.platforms = list(profile_cfg.get("default_platforms") or ["x", "github", "hn", "bilibili", "xiaohongshu", "wechat_mp", "aihot"])
        if not intent.required_platforms:
            req_from_prof = list(profile_cfg.get("required_platforms") or [])
            # Only require platforms that are within the requested platform scope
            scoped_req = [p for p in req_from_prof if p in intent.platforms]
            intent.required_platforms = scoped_req if scoped_req else list(intent.platforms)
        if not intent.required_roles:
            intent.required_roles = list(profile_cfg.get("required_roles") or [EvidenceRole.DISCOVERY])

        # Expand simple single-string CLI query into structured multi-facet QueryIR using Lexicon relations
        lex_meta = self._expand_facets_with_lexicon(intent, query_en_override, profile_cfg)

        # Phased browser sampling budget allocation (Codex P0 patch §1.4)
        sampling_cfg = profile_cfg.get("sampling_budget") or {
            "max_browser_actions": 18 if intent.depth == "thorough" else (12 if intent.depth == "standard" else 5),
            "discovery_ratio": 0.55,
            "verification_ratio": 0.25,
            "discussions_ratio": 0.20,
        }
        max_b = int(sampling_cfg.get("max_browser_actions", 15))
        plan_meta = {
            "profile_id": profile_cfg.get("id", intent.profile),
            "min_required_coverage_ratio": float(profile_cfg.get("min_required_coverage_ratio", 0.8)),
            "lexicon_matched_concepts": lex_meta["matched_concepts"],
            "semantic_expansion_complete": lex_meta["semantic_expansion_complete"],
            "negative_terms": lex_meta["negative_terms"],
            "browser_budget": {
                "total": 0 if intent.no_browser else max_b,
                "discovery": 0 if intent.no_browser else max(1, round(max_b * float(sampling_cfg.get("discovery_ratio", 0.55)))),
                "verification": 0 if intent.no_browser else max(1, round(max_b * float(sampling_cfg.get("verification_ratio", 0.25)))),
                "discussions": 0 if intent.no_browser else max(0, round(max_b * float(sampling_cfg.get("discussions_ratio", 0.20)))),
            },
        }
        if lex_meta["negative_terms"]:
            existing_neg = set(intent.constraints.exclude_topics)
            for nt in lex_meta["negative_terms"]:
                if nt not in existing_neg:
                    intent.constraints.exclude_topics.append(nt)
        return intent, plan_meta

    def _expand_facets_with_lexicon(
        self, intent: QueryIR, query_en_override: str | None, profile_cfg: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        p_cfg = profile_cfg or {}
        matched_concepts: list[str] = []
        negative_terms: list[str] = []
        raw_q = intent.raw_query.strip()
        q_lower = raw_q.lower()

        cross_en: list[str] = [query_en_override.strip()] if query_en_override else []
        aliases_zh: list[str] = []
        pain_zh: list[str] = []
        entities: list[str] = []

        for concept in self.kb.lexicons:
            triggers = [str(t).lower() for t in (concept.get("triggers") or [])]
            if any(t and (t in q_lower or q_lower in t) for t in triggers):
                matched_concepts.append(str(concept.get("id") or "concept"))
                rels = concept.get("relations") or {}
                for t in rels.get("CROSS_LANG") or []:
                    if t not in cross_en:
                        cross_en.append(str(t))
                for t in rels.get("ALIAS") or []:
                    if t not in aliases_zh:
                        aliases_zh.append(str(t))
                for t in rels.get("PAIN") or []:
                    if t not in pain_zh:
                        pain_zh.append(str(t))
                for t in rels.get("DOWNSTREAM") or []:
                    if t not in pain_zh:
                        pain_zh.append(str(t))
                for t in rels.get("ENTITY") or []:
                    if t not in entities:
                        entities.append(str(t))
                for t in rels.get("NEGATIVE") or []:
                    if t not in negative_terms:
                        negative_terms.append(str(t))

        has_cjk = _contains_cjk(raw_q)
        if not has_cjk and raw_q and raw_q not in cross_en:
            cross_en.insert(0, raw_q)

        # Extract any ASCII product/tech token inside mixed Chinese query (e.g. "Claude Code 写周报" -> "Claude Code")
        ascii_tokens = [m.group(0).strip() for m in re.finditer(r"[A-Za-z][A-Za-z0-9._+-]{1,}(?:\s+[A-Za-z][A-Za-z0-9._+-]{1,})*", raw_q)]
        for tok in ascii_tokens:
            if len(tok) >= 3 and tok.upper() != "AI" and tok not in cross_en:
                cross_en.append(tok)

        if not intent.facets:
            zh_core = [raw_q] if has_cjk else []
            if has_cjk:
                for a in aliases_zh[:2]:
                    if a not in zh_core:
                        zh_core.append(a)
            else:
                # For pure English queries, keep 1 Chinese alias after primary English terms
                zh_core = aliases_zh[:1]
            en_core = [raw_q] if (not has_cjk and raw_q) else []
            for ce in cross_en:
                if ce not in en_core and len(en_core) < 3:
                    en_core.append(ce)

            intent.facets.append(
                QueryFacet(
                    id="core_discovery",
                    role=EvidenceRole.DISCOVERY,
                    terms_zh=zh_core,
                    terms_en=en_core,
                )
            )
            if pain_zh:
                rotated_pain = deterministic_rotate(pain_zh, intent.rotate_words)
                intent.facets.append(
                    QueryFacet(
                        id="user_pain_demand",
                        role=EvidenceRole.DEMAND,
                        terms_zh=rotated_pain[:3],
                        platforms=["xiaohongshu", "douyin", "bilibili", "zhihu"],
                    )
                )
            if has_cjk and EvidenceRole.SUPPLY in (p_cfg.get("required_roles") or [EvidenceRole.SUPPLY]):
                intent.facets.append(
                    QueryFacet(
                        id="chinese_supply_check",
                        role=EvidenceRole.SUPPLY,
                        terms_zh=[raw_q],
                        platforms=["wechat_mp", "bilibili", "xiaohongshu", "x"],
                    )
                )
            # Profile-driven COUNTER / risk / friction facet (e.g. product-intel & investor-pulse)
            if EvidenceRole.COUNTER in (p_cfg.get("required_roles") or []):
                counter_suffix_zh = list(p_cfg.get("counter_suffix_zh") or ["避坑", "替代"])
                counter_suffix_en = list(p_cfg.get("counter_suffix_en") or ["issues", "alternative"])
                en_seed = en_core[0] if en_core else raw_q
                c_zh = [f"{raw_q} {counter_suffix_zh[0]}"] if has_cjk else []
                c_en = [f"{en_seed} {counter_suffix_en[0]}"] if en_seed else []
                intent.facets.append(
                    QueryFacet(
                        id="profile_counter_check",
                        role=EvidenceRole.COUNTER,
                        terms_zh=c_zh,
                        terms_en=c_en,
                        platforms=list(p_cfg.get("counter_platforms") or ["hn", "reddit", "xiaohongshu", "zhihu", "v2ex"]),
                    )
                )
            if entities and intent.depth == "thorough":
                intent.facets.append(
                    QueryFacet(
                        id="benchmark_entities",
                        role=EvidenceRole.CORROBORATION,
                        terms_en=entities[:2],
                        terms_zh=entities[:2],
                        platforms=["x", "github", "hn", "wechat_mp"],
                    )
                )
        else:
            # Enrich caller-supplied QueryIR facets with lexicon cross-lang if missing
            for f in intent.facets:
                if not f.terms_en and cross_en:
                    f.terms_en = list(cross_en[:2])

        semantic_complete = bool(cross_en) or not has_cjk
        return {
            "matched_concepts": matched_concepts,
            "semantic_expansion_complete": semantic_complete,
            "negative_terms": negative_terms,
        }
