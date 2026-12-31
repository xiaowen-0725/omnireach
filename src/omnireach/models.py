"""Domain contracts and typed schemas for OmniReach v3.0."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from typing import Any


def _safe_int(val: Any, default: int | None, min_v: int | None = None, max_v: int | None = None) -> int | None:
    if val is None or isinstance(val, bool):
        return default
    try:
        num = int(val)
    except (ValueError, TypeError):
        return default
    if min_v is not None and num < min_v:
        num = min_v
    if max_v is not None and num > max_v:
        num = max_v
    return num


def _safe_float(val: Any, default: float = 0.0, min_v: float = 0.0, max_v: float = 1000.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (ValueError, TypeError):
        return default
    if not math.isfinite(num):
        return default
    if num < min_v:
        return min_v
    if num > max_v:
        return max_v
    return num


class EvidenceRole:
    DEMAND = "demand"
    SUPPLY = "supply"
    PRIMARY = "primary"
    CORROBORATION = "corroboration"
    COUNTER = "counter"
    MATERIAL = "material"
    DISCOVERY = "discovery"


class EvidenceGrade:
    SNIPPET = "snippet"
    RANKING_ENTRY = "ranking_entry"
    CURATED_DIGEST = "curated_digest"
    PROVIDER_DIGEST = "provider_digest"
    PLATFORM_META = "platform_meta"
    VERIFIED_BODY = "verified_body"


class AttemptStatus:
    VALID_HIT = "VALID_HIT"
    VALID_EMPTY = "VALID_EMPTY"
    PARTIAL = "PARTIAL"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    PROTOCOL_BROKEN = "PROTOCOL_BROKEN"
    PARSE_DRIFT = "PARSE_DRIFT"
    FILTER_MISMATCH = "FILTER_MISMATCH"
    FALSE_200_BLOCK = "FALSE_200_BLOCK"
    ENV_OFFLINE = "ENV_OFFLINE"
    QUOTA_HALTED = "QUOTA_HALTED"
    LICENSE_SKIPPED = "LICENSE_SKIPPED"
    TIMEOUT = "TIMEOUT"


class RetrievalMethod:
    KEYWORD_SEARCH = "KEYWORD_SEARCH"
    RANKING_SCAN = "RANKING_SCAN"
    TIME_SLICE = "TIME_SLICE"
    ENTITY_SCAN = "ENTITY_SCAN"
    SUBSCRIPTION_SCAN = "SUBSCRIPTION_SCAN"
    DISCUSSION_MINING = "DISCUSSION_MINING"
    DETAIL_FETCH = "DETAIL_FETCH"


@dataclass
class QueryFacet:
    id: str
    role: str = EvidenceRole.DISCOVERY
    terms_zh: list[str] = field(default_factory=list)
    terms_en: list[str] = field(default_factory=list)
    platforms: list[str] = field(default_factory=list)


@dataclass
class QueryConstraints:
    published_within: str | None = "7d"
    min_likes: int | None = None
    min_reads: int | None = None
    min_stars: int | None = None
    min_play: int | None = None
    exclude_replies: bool = True
    exclude_topics: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    sort: str = "popular"
    limit_per_platform: int = 15


@dataclass
class QueryIR:
    raw_query: str
    objective: str = ""
    profile: str = "creator-topic"
    audience: str = ""
    operation: str = "search_content"
    facets: list[QueryFacet] = field(default_factory=list)
    constraints: QueryConstraints = field(default_factory=QueryConstraints)
    platforms: list[str] = field(default_factory=list)
    required_platforms: list[str] = field(default_factory=list)
    required_roles: list[str] = field(default_factory=list)
    depth: str = "standard"  # quick | standard | thorough
    commercial: bool = False
    allow_paid: bool = False
    max_cost_usd: float = 0.0
    max_cost_cny: float = 0.0
    no_browser: bool = False
    wake_browser: bool = False
    rotate_words: int = 5
    expand_round2: bool = False
    enrich_authors: bool = False
    enrich_authors_limit: int = 8
    token_budget: int = 6000
    intent_version: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "QueryIR":
        raw_facets = data.get("facets") or []
        facets: list[QueryFacet] = []
        for idx, rf in enumerate(raw_facets):
            terms = rf.get("terms") or {}
            facets.append(
                QueryFacet(
                    id=str(rf.get("id") or f"facet_{idx+1}"),
                    role=str(rf.get("role") or EvidenceRole.DISCOVERY),
                    terms_zh=list(terms.get("zh") or rf.get("terms_zh") or []),
                    terms_en=list(terms.get("en") or rf.get("terms_en") or []),
                    platforms=list(rf.get("platforms") or []),
                )
            )
        rc = data.get("constraints") or {}
        cov = data.get("coverage") or {}
        constraints = QueryConstraints(
            published_within=rc.get("published_within", "7d"),
            min_likes=_safe_int(rc.get("min_likes"), None, min_v=0),
            min_reads=_safe_int(rc.get("min_reads"), None, min_v=0),
            min_stars=_safe_int(rc.get("min_stars"), None, min_v=0),
            min_play=_safe_int(rc.get("min_play"), None, min_v=0),
            exclude_replies=bool(rc.get("exclude_replies", True)),
            exclude_topics=list(rc.get("exclude_topics") or []),
            languages=list(rc.get("languages") or cov.get("languages") or []),
            sort=str(rc.get("sort") or "popular"),
            limit_per_platform=_safe_int(rc.get("limit_per_platform"), 15, min_v=1, max_v=50) or 15,
        )
        raw_q = str(data.get("raw_query") or data.get("objective") or "")
        if not raw_q and facets:
            first_terms = facets[0].terms_zh or facets[0].terms_en
            raw_q = first_terms[0] if first_terms else "research_intent"
        return cls(
            raw_query=raw_q,
            objective=str(data.get("objective") or raw_q),
            profile=str(data.get("profile") or "creator-topic"),
            audience=str(data.get("audience") or ""),
            operation=str(data.get("operation") or "search_content"),
            facets=facets,
            constraints=constraints,
            platforms=list(data.get("platforms") or []),
            required_platforms=list(data.get("required_platforms") or cov.get("required_platforms") or []),
            required_roles=list(data.get("required_roles") or cov.get("required_roles") or []),
            depth=str(data.get("depth") or "standard"),
            commercial=bool(data.get("commercial", False)),
            allow_paid=bool(data.get("allow_paid", False)),
            max_cost_usd=_safe_float(data.get("max_cost_usd"), 0.0, min_v=0.0, max_v=500.0),
            max_cost_cny=_safe_float(data.get("max_cost_cny"), 0.0, min_v=0.0, max_v=3000.0),
            no_browser=bool(data.get("no_browser", False)),
            wake_browser=bool(data.get("wake_browser", False)),
            rotate_words=_safe_int(data.get("rotate_words"), 5, min_v=1, max_v=20) or 5,
            expand_round2=bool(data.get("expand_round2", False)),
            enrich_authors=bool(data.get("enrich_authors", False)),
            enrich_authors_limit=_safe_int(data.get("enrich_authors_limit"), 8, min_v=1, max_v=20) or 8,
            token_budget=_safe_int(data.get("token_budget"), 6000, min_v=500, max_v=50000) or 6000,
            intent_version=_safe_int(data.get("intent_version"), 1, min_v=1) or 1,
        )


@dataclass
class CompiledRoute:
    route_id: str
    platform: str
    provider_id: str
    endpoint_id: str
    track_id: str
    track_kind: str  # native_index | semantic_index | entity_pool | ranking_board | curated_hub
    gear: int  # 1 | 2 | 3 | 4
    lane: str  # fast | browser | metered
    tier: int  # 0 | 1 | 2 | 3
    method: str
    facet_id: str
    evidence_role: str
    term_used: str
    compiled_query: str
    params: dict[str, Any] = field(default_factory=dict)
    constraint_report: dict[str, str] = field(default_factory=dict)
    required_fields: list[str] = field(default_factory=lambda: ["title", "url"])


@dataclass
class Observation:
    source_provider: str
    kind: str  # ranking | editorial_pick | metric_snapshot
    label: str
    rank: int | None = None
    score: float | None = None
    url: str | None = None
    observed_at: str | None = None


@dataclass
class CommentSample:
    text: str
    likes: int | None = None
    author: str | None = None
    is_question: bool = False
    pain_tags: list[str] = field(default_factory=list)


@dataclass
class CalibratedSignal:
    metric_kind: str
    value: float | None
    baseline_median: float | None = None
    baseline_sample_size: int | None = None
    baseline_quality: str = "unavailable"  # high | medium | low | unavailable
    age_bucket: str = "unknown"  # 24h | 7d | 30d | 90d | evergreen | unknown
    risk_flags: list[str] = field(default_factory=list)


@dataclass
class EvidenceItem:
    item_id: str
    canonical_url: str
    platform: str
    title: str
    excerpt: str = ""
    body: str | None = None
    fetch_url: str | None = None
    origin_id: str = ""
    actor_id: str = ""
    discovered_by_providers: list[str] = field(default_factory=list)
    discovered_by_indexes: list[str] = field(default_factory=list)
    matched_tracks: list[str] = field(default_factory=list)
    matched_facets: list[str] = field(default_factory=list)
    matched_variants: dict[str, int] = field(default_factory=dict)  # index_key -> best 1-based rank
    evidence_role: str = EvidenceRole.DISCOVERY
    evidence_grade: str = EvidenceGrade.PLATFORM_META
    author: dict[str, Any] = field(
        default_factory=lambda: {"id": None, "name": None, "handle": None, "followers": None}
    )
    published_at: str | None = None
    discovered_at: str | None = None
    language: str | None = None
    duration_sec: int | None = None
    metrics: dict[str, int | None] = field(
        default_factory=lambda: {
            "likes": None,
            "comments": None,
            "shares": None,
            "saves": None,
            "views": None,
            "reads": None,
            "stars": None,
            "forks": None,
            "score": None,
        }
    )
    approx_metrics: bool = False
    calibrated_signal: CalibratedSignal | None = None
    observations: list[Observation] = field(default_factory=list)
    top_comments: list[CommentSample] = field(default_factory=list)
    integrity_flags: list[str] = field(default_factory=list)
    retrieval_rrf_score: float = 0.0


@dataclass
class AttemptRecord:
    route_id: str
    platform: str
    provider_id: str
    endpoint_id: str
    track_id: str
    gear: int
    term_used: str
    compiled_query: str
    status: str
    raw_count: int = 0
    valid_count: int = 0
    elapsed_ms: int = 0
    error_detail: str | None = None
    constraint_report: dict[str, str] = field(default_factory=dict)


@dataclass
class PlatformCoverageEntry:
    platform: str
    required: bool
    status: str  # online_hit | online_zero | degraded_hit | blindspot_skipped | dormant_unconfigured
    valid_items: int = 0
    providers_tried: list[str] = field(default_factory=list)
    providers_succeeded: list[str] = field(default_factory=list)
    constraint_report: dict[str, str] = field(default_factory=dict)
    platform_metrics_summary: dict[str, Any] = field(default_factory=dict)
    action_hint: str | None = None


@dataclass
class GapItem:
    gap_id: str
    platform: str
    capability: str
    facet_id: str
    reason: str
    suggested_providers: list[str] = field(default_factory=list)
    estimated_cost: str | None = None


@dataclass
class AssessmentVector:
    relevance: float = 0.0
    demand_strength: float = 0.0
    supply_density: float = 0.0
    trend_strength: float = 0.0
    independent_origins: int = 0
    independent_actors: int = 0
    overseas_independent_actors: int = 0
    chinese_verified_hits: int = 0
    required_coverage_required: int = 0
    required_coverage_completed: int = 0
    required_coverage_ratio: float = 1.0
    contradiction_count: int = 0
    conclusion_status: str = "supported"
    conclusion_reasons: list[str] = field(default_factory=list)
    discovered_expansion_terms: list[str] = field(default_factory=list)


@dataclass
class EvidenceEnvelope:
    schema_version: str
    run_id: str
    request: dict[str, Any]
    coverage_ledger: dict[str, PlatformCoverageEntry]
    assessment: AssessmentVector
    items: list[EvidenceItem]
    gaps: list[GapItem]
    attempts: list[AttemptRecord]
    dormant_slots: list[dict[str, Any]]
    hygiene_stats: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
