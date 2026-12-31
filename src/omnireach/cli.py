"""M1: Dual-Mode CLI & Strict Policy Gate for OmniReach v3.0."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from omnireach import __version__
from omnireach.models import EvidenceEnvelope, QueryConstraints, QueryIR
from omnireach.planner import KnowledgeBase
from omnireach.runtime import OmniReachEngine, probe_opencli_bridge
from omnireach.state import StateStore
from omnireach.yaml_lite import dumps_yaml, load_file


def render_markdown_envelope(env: dict[str, Any], explain: bool = False) -> str:
    req = env.get("request") or {}
    ass = env.get("assessment") or {}
    lines: list[str] = []
    lines.append(f"# OmniReach v{env.get('schema_version', '3.0')} 证据报告 (`{env.get('run_id')}`)")
    lines.append(
        f"- **检索目标**: `{req.get('objective') or req.get('raw_query')}` ｜ **场景透镜**: `{req.get('profile')}` ｜ **深度**: `{req.get('depth')}` ｜ **耗时**: `{req.get('elapsed_ms')}ms`"
    )
    lines.append(
        f"- **综合结论状态**: **`{ass.get('conclusion_status')}`** ｜ **必查渠道完成率**: `{ass.get('required_coverage_completed')}/{ass.get('required_coverage_required')} ({ass.get('required_coverage_ratio', 0)*100:.0f}%)`"
    )
    if req.get("round2_expansion_terms"):
        lines.append(f"- **二轮联想扩词**: `{', '.join(req['round2_expansion_terms'])}`")
    if isinstance(req.get("author_enrichment"), dict):
        ae = req["author_enrichment"]
        lines.append(
            f"- **作者粉丝与基线二阶核验**: `{ae.get('status')}` (核验 `{ae.get('enriched_authors', 0)}/{ae.get('selected_targets', 0)}` 位作者, 补全 `{ae.get('updated_items', 0)}` 条证据)"
        )
    if req.get("resumed_from"):
        lines.append(f"- **断点续跑来源**: `{req['resumed_from']}` (补跑平台: `{','.join(req.get('resumed_platforms') or [])}`)")
    lines.append(
        f"- **多维评判向量**: 需求强度 `{ass.get('demand_strength')}` · 供给密度 `{ass.get('supply_density')}` · 独立原始出处 `{ass.get('independent_origins')}` · 独立发声主体 `{ass.get('independent_actors')}`"
    )
    for reason in ass.get("conclusion_reasons") or []:
        lines.append(f"  - 依据: {reason}")

    lines.append("\n## 渠道覆盖与盲区账本 (Coverage Ledger)")
    for plat, entry in (env.get("coverage_ledger") or {}).items():
        req_badge = "必查" if entry.get("required") else "可选"
        st = entry.get("status")
        icon = "✅" if st == "online_hit" else ("⚪" if st == "online_zero" else ("⚠️" if st == "degraded_hit" else "❌"))
        provs = ",".join(entry.get("providers_succeeded") or entry.get("providers_tried") or ["-"])
        hint = f" — 💡 {entry['action_hint']}" if entry.get("action_hint") else ""
        lines.append(f"- {icon} **`{plat}`** [{req_badge}] `{st}`: `{entry.get('valid_items', 0)}` 条有效证据 (途径: `{provs}`){hint}")

    items = env.get("items") or []
    lines.append(f"\n## 核心去重与校准证据 ({len(items)} 条独立出处)")
    for idx, it in enumerate(items, start=1):
        cal = it.get("calibrated_signal") or {}
        cal_str = ""
        if cal.get("value") is not None:
            risk = f" ⚠️{','.join(cal['risk_flags'])}" if cal.get("risk_flags") else ""
            cal_str = f" ｜ **{cal.get('metric_kind')}: {cal.get('value')}x** ({cal.get('baseline_quality')}{risk})"
        flags_str = f" ｜ 🚩`{','.join(it['integrity_flags'])}`" if it.get("integrity_flags") else ""
        metrics = {k: v for k, v in (it.get("metrics") or {}).items() if v is not None}
        m_str = " ".join(f"{k}={v}" for k, v in metrics.items())
        pub = (it.get("published_at") or "时间未知")[:10]
        author_obj = it.get("author") or {}
        author_name = author_obj.get("name") or author_obj.get("handle") or "未知作者"
        author_fans = author_obj.get("followers")
        author_disp = f"{author_name} (粉丝:{author_fans})" if author_fans is not None else author_name
        extra_ratio = ""
        if author_fans and author_fans > 0 and metrics.get("likes") is not None and cal.get("metric_kind") != "like_fan_ratio":
            lfr = round(metrics["likes"] / float(author_fans), 2)
            extra_ratio = f" ｜ 赞粉比: `{lfr}x`"
        lines.append(
            f"{idx}. **[{it.get('platform')}] {it.get('title')}** (`{it.get('evidence_grade')}` · `{it.get('evidence_role')}`){cal_str}{flags_str}"
        )
        lines.append(f"   - 作者: `{author_disp}` ｜ 发布: `{pub}` ｜ 指标: `{m_str or 'null'}`{extra_ratio} ｜ 发现源: `{','.join(it.get('discovered_by_providers') or [])}`")
        lines.append(f"   - 链接: {it.get('canonical_url')}")
        if it.get("excerpt"):
            lines.append(f"   - 摘录: {it['excerpt'][:200]}")
        for obs in it.get("observations") or []:
            lines.append(f"   - 🏅 观测背书: [{obs.get('source_provider')}] {obs.get('label')}")
        for cmt in (it.get("top_comments") or [])[:3]:
            q_tag = "❓追问" if cmt.get("is_question") else "💬热评"
            lines.append(f"   - {q_tag} ({cmt.get('likes') or 0}赞): {cmt.get('text')}")

    gaps = env.get("gaps") or []
    if gaps:
        lines.append(f"\n## 待补齐缺口 (Gaps: {len(gaps)})")
        for g in gaps:
            lines.append(f"- `{g.get('platform')}` ({g.get('capability')}): {g.get('reason')} → 可选补位源: `{','.join(g.get('suggested_providers') or [])}`")

    if explain:
        lines.append("\n## 执行轨迹明细 (--explain)")
        for a in env.get("attempts") or []:
            lines.append(
                f"- `{a.get('platform')}` [G{a.get('gear')} `{a.get('provider_id')}`] query=`{a.get('compiled_query')}` → **`{a.get('status')}`** ({a.get('valid_count')}/{a.get('raw_count')} items, {a.get('elapsed_ms')}ms) {a.get('error_detail') or ''}"
            )
    return "\n".join(lines)


def _output(data: dict[str, Any], fmt: str, explain: bool = False) -> None:
    if fmt == "json":
        if not explain and "attempts" in data:
            data = dict(data)
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif fmt == "yaml":
        print(dumps_yaml(data))
    else:
        print(render_markdown_envelope(data, explain=explain))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="omnireach",
        description="OmniReach v3.0 — Universal Multi-Source Intelligence Router & Provenance Fusion CLI",
    )
    p.add_argument("--version", action="version", version=f"omnireach {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    # 1. search: simple human / quick agent query mode
    s_search = sub.add_parser("search", help="Search across platforms with automatic lexicon & dialect compilation")
    s_search.add_argument("query", help="Primary search query (Chinese or English)")
    s_search.add_argument("--query-en", help="Optional explicit English technical query override")
    s_search.add_argument("--profile", default="creator-topic", help="Research profile lens (default: creator-topic)")
    s_search.add_argument("--platforms", help="Comma-separated platform IDs override (e.g. x,github,hn,bilibili,xiaohongshu,wechat_mp,aihot)")
    s_search.add_argument("--required-platforms", help="Comma-separated required denominator platforms")
    s_search.add_argument("--depth", choices=["quick", "standard", "thorough"], default="standard")
    s_search.add_argument("--time", default="7d", help="Time window: 24h, 7d, 30d, 90d, all (default: 7d)")
    s_search.add_argument("--sort", choices=["popular", "latest", "relevance"], default="popular")
    s_search.add_argument("--min-likes", type=int, default=None)
    s_search.add_argument("--min-stars", type=int, default=None)
    s_search.add_argument("--limit", type=int, default=15)
    s_search.add_argument("--rotate", type=int, default=5, help="Deterministic daily task-word rotation count")
    s_search.add_argument("--expand", action="store_true", help="Enable bounded 2nd-round expansion from autocomplete & Round-1 comments (max 2 terms)")
    s_search.add_argument("--enrich-authors", action="store_true", help="Stage-2 audit top Xiaohongshu/Douyin authors' follower counts & recent note medians via EGO-Browser")
    s_search.add_argument("--enrich-limit", type=int, default=8, help="Max unique authors to audit when --enrich-authors is enabled (default: 8)")
    s_search.add_argument("--no-browser", action="store_true", help="Skip Gear-2/3 browser channels")
    s_search.add_argument("--wake-browser", action="store_true", help="Auto-wake Chrome Profile if OpenCLI bridge is offline")
    s_search.add_argument("--commercial", action="store_true", help="Enforce commercial-use license filter (skips non-commercial sources like AIHOT)")
    s_search.add_argument("--allow-paid", action="store_true", help="Explicitly unlock Tier-3 metered paid providers")
    s_search.add_argument("--max-cost-usd", type=float, default=0.0, help="Hard USD ceiling when --allow-paid is set")
    s_search.add_argument("--max-cost-cny", type=float, default=0.0, help="Hard CNY ceiling when --allow-paid is set")
    s_search.add_argument("--token-budget", type=int, default=6000)
    s_search.add_argument("--explain", action="store_true", help="Include per-attempt execution trace")
    s_search.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 2. run: structured QueryIR mode for AI Agents
    s_run = sub.add_parser("run", help="Execute a structured multi-facet ResearchIntent / QueryIR YAML or JSON file")
    s_run.add_argument("--intent", required=True, help="Path to QueryIR YAML/JSON file (or '-' for stdin)")
    s_run.add_argument("--allow-paid", action="store_true")
    s_run.add_argument("--max-cost-usd", type=float, default=None)
    s_run.add_argument("--max-cost-cny", type=float, default=None)
    s_run.add_argument("--no-browser", action="store_true")
    s_run.add_argument("--expand", action="store_true", help="Enable bounded 2nd-round expansion")
    s_run.add_argument("--enrich-authors", action="store_true", help="Stage-2 audit top Xiaohongshu/Douyin authors' follower counts & recent medians via EGO-Browser")
    s_run.add_argument("--enrich-limit", type=int, default=None, help="Max unique authors to audit when --enrich-authors is enabled")
    s_run.add_argument("--commercial", action="store_true")
    s_run.add_argument("--explain", action="store_true")
    s_run.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="json")

    # 3. hot: hot rankings & AIHOT trending events
    s_hot = sub.add_parser("hot", help="Fetch multi-platform hot rankings & clustered trending topics")
    s_hot.add_argument("--platforms", default="aihot,hn,github", help="Comma-separated ranking platforms")
    s_hot.add_argument("--limit", type=int, default=15)
    s_hot.add_argument("--no-browser", action="store_true")
    s_hot.add_argument("--explain", action="store_true")
    s_hot.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 4. status: strictly read-only health, matrix, and dormant slot inspection (Codex P0 patch §1.6)
    s_status = sub.add_parser("status", help="Read-only inspection of capability health, cooldowns, matrix, and dormant key slots")
    s_status.add_argument("--matrix", action="store_true", help="Show full Platform × Track × Provider readiness matrix")
    s_status.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 5. explain: inspect stored run details offline
    s_exp = sub.add_parser("explain", help="Inspect a completed run's execution trace and assessment from state.sqlite")
    s_exp.add_argument("run_id", help="Run ID to inspect")
    s_exp.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 6. fill-gaps: orthogonal gap-filling command (never mutates via `status`!)
    s_fill = sub.add_parser("fill-gaps", help="Re-run only missing/skipped gap platforms from a previous run and merge results")
    s_fill.add_argument("run_id", help="Previous Run ID whose gaps should be filled")
    s_fill.add_argument("--allow-paid", action="store_true", help="Required if gap filling needs paid Tier-3 providers")
    s_fill.add_argument("--max-cost-usd", type=float, default=0.0)
    s_fill.add_argument("--max-cost-cny", type=float, default=0.0)
    s_fill.add_argument("--wake-browser", action="store_true")
    s_fill.add_argument("--explain", action="store_true")
    s_fill.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 7. resume: checkpoint resume for partial/interrupted runs
    s_res = sub.add_parser("resume", help="Resume an interrupted/partial run without re-running completed platforms")
    s_res.add_argument("run_id", help="Run ID to resume")
    s_res.add_argument("--allow-paid", action="store_true")
    s_res.add_argument("--max-cost-usd", type=float, default=0.0)
    s_res.add_argument("--max-cost-cny", type=float, default=0.0)
    s_res.add_argument("--wake-browser", action="store_true")
    s_res.add_argument("--explain", action="store_true")
    s_res.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 8. suggest: zero-key multi-platform autocomplete & Google Trends discovery
    s_sug = sub.add_parser("suggest", help="Harvest zero-key autocomplete pain queries & Google Trends")
    s_sug.add_argument("query", help="Seed keyword (Chinese or English)")
    s_sug.add_argument("--sources", default="bilibili,youtube,google,baidu", help="Comma-separated: bilibili,youtube,google,baidu,trends")
    s_sug.add_argument("--geo", default="US", help="Geo region for Google Trends RSS (e.g. US, TW, JP)")
    s_sug.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 9. watch: incremental creator/account watchlist monitoring (NEW_ITEM + SIGNAL_CROSSED)
    s_watch = sub.add_parser("watch", help="Incremental watchlist monitoring for benchmark creators & repos")
    w_sub = s_watch.add_subparsers(dest="watch_action", required=True)
    w_add = w_sub.add_parser("add", help="Add or update a watched creator/account")
    w_add.add_argument("--platform", required=True, help="Platform ID: x, github, youtube, xiaohongshu, douyin")
    w_add.add_argument("--actor", required=True, help="Handle / owner / channel ID")
    w_add.add_argument("--label", default=None, help="Human-friendly display label")
    w_add.add_argument("--threshold", type=float, default=3.0, help="Outlier breakout ratio threshold (default: 3.0)")
    w_add.add_argument("--lookback-days", type=int, default=14, help="Days to re-evaluate old posts for SIGNAL_CROSSED")
    w_add.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    w_ls = w_sub.add_parser("list", help="List monitored watchlist targets")
    w_ls.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    w_rm = w_sub.add_parser("remove", help="Remove a watchlist target by watch_id")
    w_rm.add_argument("watch_id")
    w_rm.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    w_chk = w_sub.add_parser("check", help="Run incremental check across watchlist targets")
    w_chk.add_argument("--id", dest="watch_id", default=None, help="Optional single watch_id to check")
    w_chk.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 10. discussions: raw comment & issue pain-point mining + deterministic clustering (`read_discussions`)
    s_disc = sub.add_parser("discussions", help="Mine & cluster raw comments/issues for pain points, pricing friction & questions")
    s_disc.add_argument("--run", dest="run_id", default=None, help="Mine top discussable items from a stored run_id")
    s_disc.add_argument("--url", action="append", default=[], help="Direct URL(s) to fetch raw discussions from (bilibili/hn/v2ex/github/opencli)")
    s_disc.add_argument("--top", type=int, default=5, help="Top N discussable items to fetch when using --run (default: 5)")
    s_disc.add_argument("--limit", type=int, default=20, help="Max raw comments/issues per URL (default: 20)")
    s_disc.add_argument("--no-browser", action="store_true", help="Skip OpenCLI browser-bridged comment fetchers")
    s_disc.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 11. diff: cross-time snapshot diff between two runs (`snapshot_diff`)
    s_diff = sub.add_parser("diff", help="Compare two saved runs to track new origins, metric spikes & assessment shifts")
    s_diff.add_argument("before_run_id", help="Earlier baseline Run ID")
    s_diff.add_argument("after_run_id", help="Later comparison Run ID")
    s_diff.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    # 12. profiles: inspect all cross-industry research profile lenses (read-only)
    s_prof = sub.add_parser("profiles", help="List available cross-industry research profile lenses and their coverage contracts")
    s_prof.add_argument("-f", "--format", choices=["md", "json", "yaml"], default="md")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    kb = KnowledgeBase()
    state = StateStore()
    engine = OmniReachEngine(kb=kb, state=state)

    if args.cmd == "status":
        bridge_ok, bridge_msg = probe_opencli_bridge()
        payload: dict[str, Any] = {
            "version": __version__,
            "state_db": str(state.db_path),
            "cache_dir": str(state.cache_dir),
            "opencli_bridge": {"online": bridge_ok, "detail": bridge_msg},
            "cooldowns": state.list_health_summary(),
            "dormant_unlockable_slots": engine.compiler.list_dormant_slots(),
        }
        if args.matrix:
            payload["matrix"] = engine.compiler.build_matrix()
        if args.format == "json":
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif args.format == "yaml":
            print(dumps_yaml(payload))
        else:
            print(f"# OmniReach v{__version__} 运行状态")
            print(f"- **持久事务库**: `{payload['state_db']}`")
            print(f"- **OpenCLI 浏览器桥 (127.0.0.1:19825)**: `{'🟢 在线' if bridge_ok else '⚪ 离线 (' + bridge_msg + ')'}`")
            cds = [c for c in payload["cooldowns"] if c.get("active_cooldown")]
            print(f"- **当前冷却中能力数**: `{len(cds)}`")
            for c in cds:
                print(f"  - ⚠️ `{c['health_key']}` → `{c['failure_code']}` (剩余 `{c['remaining_sec']}s`)")
            if args.matrix:
                print("\n## 平台 × 轨道 × 手段就绪矩阵")
                for row in payload["matrix"]:
                    routes_desc = " / ".join(
                        f"[G{r['gear']} T{r['tier']} {r['provider_id']}:{r['readiness']}]" for r in row["routes"]
                    )
                    print(f"- **`{row['platform']}`** ({row['display_name']}, 默认 `{row['default_method']}`): {routes_desc}")
            print("\n## 可解锁增强槽位 (配置对应 Key 自动点亮，无 Key 0ms 隐身)")
            for sl in payload["dormant_unlockable_slots"]:
                print(f"- 🔑 **`{sl['provider_id']}`** (Tier {sl['tier']}): 覆盖 `{','.join(sl['platforms'])}` — {sl['unlock_hint']}")
        return 0

    if args.cmd == "explain":
        saved = state.load_run(args.run_id)
        if not saved:
            print(f"Run ID '{args.run_id}' not found in {state.db_path}", file=sys.stderr)
            return 2
        _output(saved["envelope"], args.format, explain=True)
        return 0

    if args.cmd == "fill-gaps":
        saved = state.load_run(args.run_id)
        if not saved:
            print(f"Run ID '{args.run_id}' not found in {state.db_path}", file=sys.stderr)
            return 2
        gaps = saved.get("gaps") or []
        gap_plats = list(dict.fromkeys(g["platform"] for g in gaps if g.get("platform")))
        if not gap_plats:
            _output(saved["envelope"], args.format, explain=args.explain)
            return 0
        prev_intent = QueryIR.from_dict(saved["intent"])
        prev_intent.platforms = gap_plats
        prev_intent.allow_paid = bool(args.allow_paid)
        prev_intent.max_cost_usd = float(args.max_cost_usd) if args.allow_paid else 0.0
        prev_intent.max_cost_cny = float(args.max_cost_cny) if args.allow_paid else 0.0
        prev_intent.wake_browser = bool(args.wake_browser)
        sup_env = engine.execute_intent(prev_intent)
        # Merge original items + newly filled gap items through M6
        from omnireach.models import CommentSample, EvidenceItem, Observation, PlatformCoverageEntry

        orig_env = saved["envelope"]
        merged_ledger: dict[str, PlatformCoverageEntry] = {}
        for pk, pv in (orig_env.get("coverage_ledger") or {}).items():
            merged_ledger[pk] = PlatformCoverageEntry(**pv)
        for pk, pv in sup_env.coverage_ledger.items():
            if pv.status in ("online_hit", "online_zero", "degraded_hit"):
                merged_ledger[pk] = pv
        combined_items: list[EvidenceItem] = []
        for raw_it in orig_env.get("items") or []:
            it_copy = dict(raw_it)
            it_copy.pop("calibrated_signal", None)
            it_copy["observations"] = [
                Observation(**o) for o in (it_copy.get("observations") or []) if isinstance(o, dict)
            ]
            it_copy["top_comments"] = [
                CommentSample(**c) for c in (it_copy.get("top_comments") or []) if isinstance(c, dict)
            ]
            combined_items.append(EvidenceItem(**it_copy))
        combined_items.extend(sup_env.items)
        full_intent = QueryIR.from_dict(saved["intent"])
        fused, assess, hstats = engine.fusion.fuse_and_assess(combined_items, merged_ledger, full_intent)
        remaining_gaps = [
            g
            for g in sup_env.gaps
            if merged_ledger.get(g.platform)
            and merged_ledger[g.platform].status not in ("online_hit", "online_zero", "degraded_hit")
        ]
        final_env = EvidenceEnvelope(
            schema_version="3.0",
            run_id=sup_env.run_id,
            request=sup_env.request,
            coverage_ledger=merged_ledger,
            assessment=assess,
            items=fused,
            gaps=remaining_gaps,
            attempts=sup_env.attempts,
            dormant_slots=sup_env.dormant_slots,
            hygiene_stats=hstats,
        )
        state.save_run(final_env.run_id, full_intent.profile, saved["intent"], final_env.to_dict())
        _output(final_env.to_dict(), args.format, explain=args.explain)
        return 0

    if args.cmd == "resume":
        res_env = engine.resume_run(
            run_id=args.run_id,
            allow_paid=bool(args.allow_paid),
            max_cost_usd=float(args.max_cost_usd) if args.allow_paid else 0.0,
            max_cost_cny=float(args.max_cost_cny) if args.allow_paid else 0.0,
            wake_browser=bool(args.wake_browser),
        )
        if not res_env:
            print(f"Run ID '{args.run_id}' not found in {state.db_path}", file=sys.stderr)
            return 2
        _output(res_env.to_dict(), args.format, explain=args.explain)
        return 0

    if args.cmd == "suggest":
        from omnireach.trends import collect_suggestions

        srcs = [x.strip() for x in args.sources.split(",") if x.strip()]
        res = collect_suggestions(args.query, engine.http, sources=srcs, geo=args.geo)
        if args.format == "json":
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.format == "yaml":
            print(dumps_yaml(res))
        else:
            print(f"# OmniReach 多平台下拉联想与趋势扩词 (`{args.query}`)")
            print(f"- **探测渠道**: `{','.join(res['sources_requested'])}` ｜ **去重候选词数**: `{len(res['ranked_suggestions'])}`")
            for idx, item in enumerate(res["ranked_suggestions"][:20], start=1):
                print(
                    f"{idx}. **{item['term']}** (`{item['intent']}`) — 来源: `{','.join(item['sources'])}` (最优位次 #{item['best_rank']})"
                )
            if res["google_trends"]:
                print(f"\n## Google Trends 实时热榜 (`{args.geo.upper()}`)")
                for idx, tr in enumerate(res["google_trends"][:10], start=1):
                    traf = f" ({tr['approx_traffic']})" if tr.get("approx_traffic") else ""
                    print(f"{idx}. {tr['term']}{traf}")
        return 0

    if args.cmd == "watch":
        from omnireach.watchlist import WatchlistEngine

        we = WatchlistEngine(state=state, http=engine.http)
        if args.watch_action == "add":
            rec = state.add_watch_target(
                platform=args.platform,
                actor_id=args.actor,
                display_label=args.label,
                threshold_ratio=args.threshold,
                lookback_days=args.lookback_days,
            )
            if args.format == "json":
                print(json.dumps(rec, ensure_ascii=False, indent=2))
            elif args.format == "yaml":
                print(dumps_yaml(rec))
            else:
                print(f"✅ 已加入盯盘监控: `{rec['watch_id']}` ({rec['platform']}:{rec['actor_id']}, 爆发阈值 `{rec['threshold_ratio']}x`, 回溯 `{rec['lookback_days']}d`)")
            return 0
        if args.watch_action == "list":
            rows = state.list_watch_targets()
            if args.format == "json":
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            elif args.format == "yaml":
                print(dumps_yaml(rows))
            else:
                print(f"# OmniReach Watchlist 盯盘名单 ({len(rows)} 个主体)")
                for r in rows:
                    print(f"- `{r['watch_id']}` **`{r['platform']}:{r['actor_id']}`** ({r['display_label']}) ｜ 爆发阈值 `{r['threshold_ratio']}x` ｜ 回溯 `{r['lookback_days']}d`")
            return 0
        if args.watch_action == "remove":
            ok = state.remove_watch_target(args.watch_id)
            out = {"watch_id": args.watch_id, "removed": ok}
            if args.format == "json":
                print(json.dumps(out, ensure_ascii=False, indent=2))
            elif args.format == "yaml":
                print(dumps_yaml(out))
            else:
                print(f"{'✅ 已移除' if ok else '⚠️ 未找到'} `{args.watch_id}`")
            return 0 if ok else 2
        if args.watch_action == "check":
            rep = we.check_targets(watch_id=args.watch_id)
            if args.format == "json":
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            elif args.format == "yaml":
                print(dumps_yaml(rep))
            else:
                print(f"# OmniReach Watchlist 增量巡检报告 (`{rep['checked_at']}`)")
                print(f"- **巡检主体**: `{rep['targets_checked']}` ｜ **触发告警事件数**: `{rep['total_events']}`")
                for res_item in rep["results"]:
                    med = res_item.get("baseline_median")
                    print(
                        f"\n## `{res_item['platform']}:{res_item['actor_id']}` ({res_item.get('display_label', '')}) — 扫描 `{res_item.get('scanned_items', 0)}` 条, 中位数基线 `{med}` ({res_item.get('metric_name')})"
                    )
                    for ev in res_item.get("events") or []:
                        badges = " ".join(
                            "🔥旧帖翻红[SIGNAL_CROSSED]" if et == "SIGNAL_CROSSED" else ("🆕新发[NEW_ITEM]" if et == "NEW_ITEM" else "📈攀升[UPDATED_ITEM]")
                            for et in ev["event_types"]
                        )
                        ratio_s = f" ({ev['ratio']}x)" if ev.get("ratio") is not None else ""
                        print(f"- {badges} **{ev['title']}** ｜ `{ev['metric_name']}={ev['metric_value']}{ratio_s}` ｜ {ev['url']}")
            return 0

    if args.cmd == "profiles":
        profs = sorted(kb.profiles.values(), key=lambda x: str(x.get("id") or ""))
        if args.format == "json":
            print(json.dumps(profs, ensure_ascii=False, indent=2))
        elif args.format == "yaml":
            print(dumps_yaml(profs))
        else:
            print(f"# OmniReach 跨行业调研场景透镜 ({len(profs)} 套)")
            for pr in profs:
                req_p = ",".join(pr.get("required_platforms") or [])
                roles = ",".join(pr.get("required_roles") or [])
                thr = float(pr.get("min_required_coverage_ratio", 0.8)) * 100
                print(f"- **`{pr.get('id')}`** ({pr.get('display_name', '')}): {pr.get('description', '')}")
                print(f"  - 必查分母: `{req_p}` (门禁 `{thr:.0f}%`) ｜ 核心证据角色: `{roles}`")
        return 0

    if args.cmd == "discussions":
        from omnireach.discussions import (
            RawDiscussionEntry,
            analyze_run_discussions,
            cluster_discussions,
            fetch_url_discussions,
        )

        if not args.run_id and not args.url:
            print("Provide --run <run_id> or at least one --url <url>", file=sys.stderr)
            return 2

        if args.run_id:
            rep = analyze_run_discussions(
                run_id=args.run_id,
                state=state,
                http=engine.http,
                top_n=args.top,
                limit_per_item=args.limit,
                no_browser=args.no_browser,
            )
            if rep is None:
                print(f"Run ID '{args.run_id}' not found in {state.db_path}", file=sys.stderr)
                return 2
        else:
            opencli_ok = False if args.no_browser else probe_opencli_bridge()[0]
            all_entries: list[RawDiscussionEntry] = []
            src_summary: list[dict[str, Any]] = []
            for u in args.url:
                fetched, st_note = fetch_url_discussions(u, engine.http, opencli_online=opencli_ok, limit=args.limit)
                all_entries.extend(fetched)
                src_summary.append({"url": u, "fetched_count": len(fetched), "status": st_note})
            rep = cluster_discussions(all_entries, source_summary=src_summary)

        if args.format == "json":
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        elif args.format == "yaml":
            print(dumps_yaml(rep))
        else:
            print(f"# OmniReach 评论痛点与追问聚类报告 (`{rep.get('evidence_grade')}`)")
            print(
                f"- **原始评论/议题样本**: `{rep['raw_comments_count']}` 条 ｜ **独立发声作者**: `{rep['distinct_authors']}` 人 ｜ **追问占比**: `{rep['question_ratio']*100:.1f}%` (`{rep['question_count']}` 条)"
            )
            for sig in rep.get("actionable_signals") or []:
                print(f"  - 🎯 {sig}")
            if rep.get("recurring_terms"):
                terms_s = ", ".join(f"{t['term']}({t['doc_freq']})" for t in rep["recurring_terms"][:10])
                print(f"- **高频痛点热词**: {terms_s}")
            print("\n## 痛点与需求聚类排行")
            for cl in rep.get("clusters") or []:
                print(
                    f"### {cl['label']} — `{cl['count']}` 条 (`{cl['share']*100:.1f}%`, 热度分 `{cl['cluster_score']}`, 累计互动 `{cl['total_likes']}`)"
                )
                for q in cl.get("representative_quotes") or []:
                    lk = f"👍{q['likes']}" if q.get("likes") is not None else "💬"
                    print(f"- [{q['platform']}] {lk} `@{q.get('author') or 'anon'}`: {q['text']} ([来源]({q['source_url']}))")
        return 0

    if args.cmd == "diff":
        from omnireach.snapshot_diff import diff_runs

        drep = diff_runs(args.before_run_id, args.after_run_id, state)
        if not drep:
            print(f"Could not load both run IDs ('{args.before_run_id}', '{args.after_run_id}') from {state.db_path}", file=sys.stderr)
            return 2
        if args.format == "json":
            print(json.dumps(drep, ensure_ascii=False, indent=2))
        elif args.format == "yaml":
            print(dumps_yaml(drep))
        else:
            print(f"# OmniReach 跨时间快照对比报告 (`{drep['before_run_id']}` ➔ `{drep['after_run_id']}`)")
            for b in drep.get("summary_bullets") or []:
                print(f"- {b}")
            ad = drep.get("assessment_delta") or {}
            print(
                f"- **评估向量变化**: 需求 `{ad.get('demand_strength_delta'):+.3f}` · 供给 `{ad.get('supply_density_delta'):+.3f}` · 趋势 `{ad.get('trend_strength_delta'):+.3f}` · 必查覆盖率 `{ad.get('required_coverage_ratio_delta'):+.3f}`"
            )
            if drep.get("metric_movers"):
                print("\n## 热度/星数显著跃升条目")
                for mv in drep["metric_movers"][:8]:
                    chg_str = ", ".join(
                        f"{k}: {v['before']}→{v['after']} ({v['pct_change']:+.1f}%)"
                        for k, v in (mv.get("metric_changes") or {}).items()
                    )
                    print(f"- **[{mv['platform']}] {mv['title']}** — `{chg_str}` ｜ {mv['canonical_url']}")
            if drep.get("new_origins"):
                print(f"\n## 新增独立出处 ({len(drep['new_origins'])} 条)")
                for nw in drep["new_origins"][:10]:
                    print(f"- 🆕 **[{nw['platform']}] {nw['title']}** ｜ {nw['canonical_url']}")
            if drep.get("coverage_changes"):
                print("\n## 渠道覆盖状态变化")
                for cc in drep["coverage_changes"]:
                    print(f"- `{cc['platform']}`: `{cc['before_status']}`({cc['before_items']}) ➔ `{cc['after_status']}`({cc['after_items']})")
        return 0

    if args.cmd == "hot":
        plats = [x.strip() for x in args.platforms.split(",") if x.strip()]
        intent = QueryIR(
            raw_query="hot_rankings",
            objective="Fetch current hot rankings and trending events",
            profile="tech-radar",
            operation="hot_rankings",
            platforms=plats,
            required_platforms=plats,
            constraints=QueryConstraints(published_within="7d", limit_per_platform=args.limit),
            depth="quick",
            no_browser=args.no_browser,
        )
        env = engine.execute_intent(intent)
        _output(env.to_dict(), args.format, explain=args.explain)
        return 0

    if args.cmd == "run":
        if args.intent == "-":
            from omnireach.yaml_lite import loads_data

            raw_doc = loads_data(sys.stdin.read())
        else:
            raw_doc = load_file(args.intent)
        intent = QueryIR.from_dict(raw_doc if isinstance(raw_doc, dict) else {})
        # Security boundary: untrusted intent YAML/JSON MUST NEVER self-authorize paid spending!
        intent.allow_paid = bool(args.allow_paid)
        if not intent.allow_paid:
            intent.max_cost_usd = 0.0
            intent.max_cost_cny = 0.0
        else:
            if args.max_cost_usd is not None:
                intent.max_cost_usd = float(args.max_cost_usd)
            if args.max_cost_cny is not None:
                intent.max_cost_cny = float(args.max_cost_cny)
        if args.no_browser:
            intent.no_browser = True
        if args.expand:
            intent.expand_round2 = True
        if args.enrich_authors:
            intent.enrich_authors = True
        if args.enrich_limit is not None:
            intent.enrich_authors_limit = max(1, min(20, int(args.enrich_limit)))
        if args.commercial:
            intent.commercial = True
        env = engine.execute_intent(intent)
        _output(env.to_dict(), args.format, explain=args.explain)
        return 0

    # Default: `search`
    plats = [x.strip() for x in args.platforms.split(",") if x.strip()] if args.platforms else []
    req_plats = [x.strip() for x in args.required_platforms.split(",") if x.strip()] if args.required_platforms else []
    intent = QueryIR(
        raw_query=args.query,
        objective=args.query,
        profile=args.profile,
        platforms=plats,
        required_platforms=req_plats,
        constraints=QueryConstraints(
            published_within=args.time,
            min_likes=args.min_likes,
            min_stars=args.min_stars,
            sort=args.sort,
            limit_per_platform=args.limit,
        ),
        depth=args.depth,
        rotate_words=args.rotate,
        expand_round2=args.expand,
        enrich_authors=args.enrich_authors,
        enrich_authors_limit=max(1, min(20, int(args.enrich_limit))),
        no_browser=args.no_browser,
        wake_browser=args.wake_browser,
        commercial=args.commercial,
        allow_paid=args.allow_paid,
        max_cost_usd=args.max_cost_usd if args.allow_paid else 0.0,
        max_cost_cny=args.max_cost_cny if args.allow_paid else 0.0,
        token_budget=args.token_budget,
    )
    env = engine.execute_intent(intent, query_en_override=args.query_en)
    _output(env.to_dict(), args.format, explain=args.explain)
    return 0
