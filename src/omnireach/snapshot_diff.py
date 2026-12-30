"""Phase 3 Cross-Time Snapshot Diff Processor (`snapshot_diff`).

Compares two OmniReach runs (before vs after) to detect newly emerged origins, dropped entries,
fast-moving metric spikes (stars/views/likes/score/comments), newly entering independent actors,
coverage status shifts, and assessment vector deltas.
"""
from __future__ import annotations

from typing import Any

from omnireach.state import StateStore

TRACKED_METRICS = ("stars", "views", "likes", "score", "comments", "saves")


def _item_key(it: dict[str, Any]) -> str:
    return str(it.get("origin_id") or it.get("canonical_url") or it.get("item_id") or "")


def diff_envelopes(before_env: dict[str, Any], after_env: dict[str, Any]) -> dict[str, Any]:
    """Deterministically diff two serialized EvidenceEnvelope dicts."""
    b_items = {_item_key(it): it for it in (before_env.get("items") or []) if _item_key(it)}
    a_items = {_item_key(it): it for it in (after_env.get("items") or []) if _item_key(it)}

    b_keys = set(b_items.keys())
    a_keys = set(a_items.keys())

    new_keys = a_keys - b_keys
    dropped_keys = b_keys - a_keys
    retained_keys = a_keys & b_keys

    new_origins = [
        {
            "origin_id": k,
            "platform": a_items[k].get("platform"),
            "title": a_items[k].get("title"),
            "canonical_url": a_items[k].get("canonical_url"),
            "actor_id": a_items[k].get("actor_id"),
            "metrics": {mk: mv for mk, mv in (a_items[k].get("metrics") or {}).items() if mv is not None},
            "rrf_score": a_items[k].get("retrieval_rrf_score", 0.0),
        }
        for k in new_keys
    ]
    new_origins.sort(key=lambda x: float(x.get("rrf_score") or 0.0), reverse=True)

    dropped_origins = [
        {
            "origin_id": k,
            "platform": b_items[k].get("platform"),
            "title": b_items[k].get("title"),
            "canonical_url": b_items[k].get("canonical_url"),
        }
        for k in dropped_keys
    ]

    metric_movers: list[dict[str, Any]] = []
    for k in retained_keys:
        bm = b_items[k].get("metrics") or {}
        am = a_items[k].get("metrics") or {}
        changes: dict[str, dict[str, Any]] = {}
        best_pct = 0.0
        best_abs = 0
        for mk in TRACKED_METRICS:
            bv = bm.get(mk)
            av = am.get(mk)
            if isinstance(bv, (int, float)) and isinstance(av, (int, float)) and av != bv:
                delta = int(av - bv)
                pct = round((delta / float(bv)) * 100.0, 1) if bv > 0 else (100.0 if delta > 0 else 0.0)
                changes[mk] = {"before": int(bv), "after": int(av), "delta": delta, "pct_change": pct}
                if abs(pct) > abs(best_pct):
                    best_pct = pct
                if abs(delta) > abs(best_abs):
                    best_abs = delta
        if changes:
            metric_movers.append(
                {
                    "origin_id": k,
                    "platform": a_items[k].get("platform"),
                    "title": a_items[k].get("title"),
                    "canonical_url": a_items[k].get("canonical_url"),
                    "metric_changes": changes,
                    "max_pct_change": best_pct,
                    "max_abs_delta": best_abs,
                }
            )
    metric_movers.sort(key=lambda m: (m["max_pct_change"], m["max_abs_delta"]), reverse=True)

    b_actors = {str(it.get("actor_id")) for it in b_items.values() if it.get("actor_id")}
    a_actors = {str(it.get("actor_id")) for it in a_items.values() if it.get("actor_id")}
    new_actors = sorted(a_actors - b_actors)

    # Coverage ledger transitions
    b_cov = before_env.get("coverage_ledger") or {}
    a_cov = after_env.get("coverage_ledger") or {}
    all_plats = sorted(set(b_cov.keys()) | set(a_cov.keys()))
    coverage_changes: list[dict[str, Any]] = []
    for plat in all_plats:
        bs = (b_cov.get(plat) or {}).get("status", "absent")
        as_ = (a_cov.get(plat) or {}).get("status", "absent")
        bc = int((b_cov.get(plat) or {}).get("valid_items") or 0)
        ac = int((a_cov.get(plat) or {}).get("valid_items") or 0)
        if bs != as_ or bc != ac:
            coverage_changes.append(
                {
                    "platform": plat,
                    "before_status": bs,
                    "after_status": as_,
                    "before_items": bc,
                    "after_items": ac,
                    "delta_items": ac - bc,
                }
            )

    # Assessment vector deltas
    ba = before_env.get("assessment") or {}
    aa = after_env.get("assessment") or {}
    assessment_delta = {
        "conclusion_before": ba.get("conclusion_status"),
        "conclusion_after": aa.get("conclusion_status"),
        "conclusion_changed": ba.get("conclusion_status") != aa.get("conclusion_status"),
        "demand_strength_delta": round(float(aa.get("demand_strength") or 0.0) - float(ba.get("demand_strength") or 0.0), 3),
        "supply_density_delta": round(float(aa.get("supply_density") or 0.0) - float(ba.get("supply_density") or 0.0), 3),
        "trend_strength_delta": round(float(aa.get("trend_strength") or 0.0) - float(ba.get("trend_strength") or 0.0), 3),
        "independent_origins_delta": int(aa.get("independent_origins") or 0) - int(ba.get("independent_origins") or 0),
        "independent_actors_delta": int(aa.get("independent_actors") or 0) - int(ba.get("independent_actors") or 0),
        "required_coverage_ratio_delta": round(
            float(aa.get("required_coverage_ratio") or 0.0) - float(ba.get("required_coverage_ratio") or 0.0), 3
        ),
    }

    summary_bullets: list[str] = [
        f"独立原始出处变化: +{len(new_origins)} 新增 / -{len(dropped_origins)} 退出 / {len(retained_keys)} 留存 (净变化 {assessment_delta['independent_origins_delta']:+d})",
        f"新进独立发声主体: {len(new_actors)} 个；指标发生显著跃升/变动条目: {len(metric_movers)} 条",
    ]
    if assessment_delta["conclusion_changed"]:
        summary_bullets.append(
            f"结论状态跃迁: {assessment_delta['conclusion_before']} -> {assessment_delta['conclusion_after']}"
        )
    if metric_movers:
        top_m = metric_movers[0]
        first_mk, first_chg = next(iter(top_m["metric_changes"].items()))
        summary_bullets.append(
            f"最大涨幅条目: [{top_m['platform']}] {top_m['title']} ({first_mk} {first_chg['before']} -> {first_chg['after']}, {first_chg['pct_change']:+.1f}%)"
        )

    return {
        "before_run_id": before_env.get("run_id"),
        "after_run_id": after_env.get("run_id"),
        "before_query": (before_env.get("request") or {}).get("raw_query"),
        "after_query": (after_env.get("request") or {}).get("raw_query"),
        "retained_count": len(retained_keys),
        "new_origins": new_origins,
        "dropped_origins": dropped_origins,
        "metric_movers": metric_movers,
        "new_actors": new_actors,
        "coverage_changes": coverage_changes,
        "assessment_delta": assessment_delta,
        "summary_bullets": summary_bullets,
    }


def diff_runs(before_run_id: str, after_run_id: str, state: StateStore) -> dict[str, Any] | None:
    """Load two stored runs from state.sqlite and compute their structured diff."""
    b_saved = state.load_run(before_run_id)
    a_saved = state.load_run(after_run_id)
    if not b_saved or not a_saved:
        return None
    return diff_envelopes(b_saved["envelope"], a_saved["envelope"])
