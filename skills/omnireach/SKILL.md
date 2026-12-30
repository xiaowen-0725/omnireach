---
name: omnireach
description: Universal multi-source search router, platform-native query dialect compiler, trends/suggest expander, and incremental Watchlist CLI (OmniReach v3.0 Phase 1+2). Use when researching topics across 17 platforms (X, GitHub, HN, Bilibili, YouTube, Xiaohongshu, WeChat MP, WeChat Channels, Douyin, Reddit, Zhihu, Weibo, V2EX, Xiaoyuzhou, AIHOT, Tophub, Global Web), mining autocomplete pain queries, or monitoring creators for new & old-post breakout signals.
---

# OmniReach v3.0 — Multi-Source Intelligence Skill

OmniReach (`omnireach`) is a zero-LLM, zero-daemon local orchestrator that compiles your research intent into platform-native query dialects, executes parallel + fallback gears across local CLIs (`gh`, `bili`, `yt-dlp`, `twitter`, `opencli`, `mcporter/exa`, `wx-downloader`), browser bridges (`OpenCLI` / `EGO-Browser TaskSpace`), curated meta-aggregators (`AIHOT`, `Tophub`, `DailyHot`), and optional API/MCP gateways (`RedFox 红狐`, `GUAIKEI 怪客`, `DataXAPI`, `Monid`, `Glasser`, `Tavily`, `Bocha`, `Metaso`, `GNews`), validates semantic health (`M4 ↔ M5`), and outputs provenance-deduplicated, platform-calibrated evidence (`EvidenceEnvelope`).

## Core Commands

Always invoke `/Users/zhoujw/develop/github/omnireach/bin/omnireach`:

### 1. Check 17-Platform Readiness Matrix & Dormant Key Slots (Strictly Read-Only)
```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach status --matrix
```

### 2. Multi-Platform Hot Rankings & Meta-Aggregator Unwrapping
```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach hot --platforms aihot,hn,github,v2ex --limit 10
```

### 3. Zero-Key Autocomplete Pain Queries & Google Trends
```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach suggest "AI写周报" --sources bilibili,youtube,google,baidu,trends --geo US
```

### 4. Quick Search + Optional Bounded 2nd-Round Expansion (`--expand`)
```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach search "Claude Code MCP" --profile creator-topic --time 7d --expand --explain
```

### 5. Structured Multi-Facet Agent Research (`QueryIR` Mode — Recommended for Complex Research)
When acting as an AI Agent conducting deep cross-language / creator-topic / product-intel research, construct a structured `QueryIR` YAML or JSON via stdin (`--intent -`) so your exact Chinese pain terms and English source terms route cleanly:

```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach run --intent - -f md --explain <<'EOF'
objective: "评估 AI 自动整理会议纪要与待办在海外的爆发度及国内自媒体供需缺口"
profile: creator-topic
depth: standard
expand_round2: true
platforms: [x, github, hn, youtube, bilibili, xiaohongshu, wechat_mp, aihot, v2ex]
required_platforms: [x, github, bilibili, xiaohongshu, wechat_mp]
constraints:
  published_within: "7d"
  sort: popular
  limit_per_platform: 10
facets:
  - id: overseas_primary
    role: discovery
    terms:
      en: ["AI meeting notes workflow", "Claude Code meeting summary"]
      zh: ["AI 会议纪要"]
    platforms: [x, github, hn, youtube, aihot]
  - id: domestic_demand
    role: demand
    terms:
      zh: ["会议录音整理太慢", "自动会议纪要"]
    platforms: [bilibili, xiaohongshu, zhihu]
  - id: domestic_supply
    role: supply
    terms:
      zh: ["AI 会议纪要 工作流"]
    platforms: [wechat_mp, bilibili, xiaohongshu]
EOF
```

### 6. Incremental Watchlist Monitoring (`NEW_ITEM` + Old-Post `SIGNAL_CROSSED`)
```bash
# Add benchmark creators/repos to incremental watchlist
/Users/zhoujw/develop/github/omnireach/bin/omnireach watch add --platform github --actor anthropics --threshold 3.0 --lookback-days 14
/Users/zhoujw/develop/github/omnireach/bin/omnireach watch add --platform youtube --actor "@NateHerk" --threshold 3.0
/Users/zhoujw/develop/github/omnireach/bin/omnireach watch list
/Users/zhoujw/develop/github/omnireach/bin/omnireach watch check
```

### 7. Checkpoint Resume & Orthogonal Gap-Filling
```bash
# Resume an interrupted or partial run (skips already-succeeded platforms!)
/Users/zhoujw/develop/github/omnireach/bin/omnireach resume <run_id> --explain

# Fill blindspot gaps (requires --allow-paid + ceiling to unlock Tier-3 paid APIs)
/Users/zhoujw/develop/github/omnireach/bin/omnireach fill-gaps <run_id> --wake-browser
```

## Guardrails & Policy Rules
- **Never spend paid API quota silently**: Tier-3 metered providers (`RedFox`, `GUAIKEI`, `Monid`, `Glasser`) are strictly locked unless the user explicitly passes `--allow-paid --max-cost-usd <N>` or `--max-cost-cny <N>`. Broker gateways (`Monid` / `Glasser`) run `/quote` preflight and verify `Idempotency-Key` before spending.
- **Never fake a blue ocean from blindspots**: Always check `assessment.conclusion_status` and `coverage_ledger`. If `conclusion_status == "insufficient_evidence"`, report which required platforms were `blindspot_skipped` and offer `resume` / `fill-gaps`.
- **Material rail isolation**: `xiaoyuzhou` (podcasts) is tagged `EvidenceRole.MATERIAL` and enriches quotes/insights without inflating mass `demand_strength`.
- **Commercial compliance**: Add `--commercial` when collecting data for commercial distribution so `non_commercial_only` sources (`AIHOT`) are skipped (`LICENSE_SKIPPED`).
