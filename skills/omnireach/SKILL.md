---
name: omnireach
description: Universal multi-source search router, platform-native query dialect compiler, discussion pain-point miner, snapshot diff engine, trends/suggest expander, and incremental Watchlist CLI (OmniReach v3.0 Complete). Use when researching topics across 17 platforms (X, GitHub, HN, Bilibili, YouTube, Xiaohongshu, WeChat MP, WeChat Channels, Douyin, Reddit, Zhihu, Weibo, V2EX, Xiaoyuzhou, AIHOT, Tophub, Global Web), mining raw comment/issue complaints & questions, comparing cross-time research snapshots, or monitoring creators for new & old-post breakout signals.
---

# OmniReach v3.0 — Complete Multi-Source Intelligence Skill

OmniReach (`omnireach`) is a zero-LLM, zero-daemon local intelligence engine that compiles your research intent into platform-native query dialects, orchestrates 17 platforms across 25 active/dormant providers (`gh`, `bili`, `yt-dlp`, `twitter`, `opencli`, `ego-browser`, `mcporter/exa`, `wx-downloader`, `AIHOT`, `Tophub`, `DailyHot`, plus optional `RedFox`, `GUAIKEI`, `DataXAPI`, `Monid`, `Glasser`, `Tavily`, `Bocha`, `Metaso`, `GNews`), validates every attempt (`M4 ↔ M5`), mines raw user discussions (`read_discussions`), diffs cross-time runs (`snapshot_diff`), and outputs provenance-calibrated evidence (`EvidenceEnvelope`).

## Command Playbook

Invoke `/Users/zhoujw/develop/github/omnireach/bin/omnireach` (or `omnireach` if `~/.local/bin` is on `PATH`):

### 1. Inspect Readiness Matrix, Dormant Slots & Cross-Industry Profiles (Read-Only)
```bash
omnireach status --matrix
omnireach profiles
```

### 2. Multi-Platform Hot Rankings & Meta-Aggregator Unwrapping
```bash
omnireach hot --platforms aihot,hn,github,v2ex --limit 10
```

### 3. Zero-Key Autocomplete Pain Mining & Google Trends
```bash
omnireach suggest "AI写周报" --sources bilibili,baidu,youtube,google,trends --geo US
```

### 4. Quick Search + Bounded 2nd-Round Expansion (`--expand`) & Low-Fan Author Audit (`--enrich-authors`)
```bash
omnireach search "Cursor" --profile product-intel --time 14d --expand --explain

# Low-follower breakout scouting on Xiaohongshu / Douyin / Bilibili (Stage-2 follower & median audit via EGO-Browser)
omnireach search "AI" --platforms xiaohongshu,douyin,bilibili --time 24h --enrich-authors --enrich-limit 8 --explain
```

### 5. Structured Multi-Facet Agent Research (`QueryIR` Mode — Recommended for Agents)
Choose the profile matching the user's goal (`creator-topic`, `product-intel`, `investor-pulse`, `tech-radar`) and pass structured `QueryIR` via `--intent -`:

- **`creator-topic`** (自媒体选题蓝海): separates overseas discovery (`en`), domestic demand pain (`zh`, `role: demand`), and domestic supply check (`zh`, `role: supply`), gated against false blue oceans when required Chinese channels are offline.
- **`product-intel`** (竞品与吐槽情报): pairs discovery with `role: counter` (bugs, pricing limits, alternatives) and follow-up `omnireach discussions --run <run_id>`.
- **`investor-pulse`** (投研交叉核验): enforces multi-origin provenance dedup + `role: corroboration` vs `role: counter` (valuation/risk bear case -> `contested_signals`).
- **`tech-radar`** (技术架构趋势): focuses on `github` (`TIME_SLICE`), `hn`, `v2ex`, `youtube`, `aihot`.

```bash
omnireach run --intent - -f md --explain <<'EOF'
objective: "拆解 Cursor 与 Claude Code 在开发者中的真实定价/限额痛点与迁移趋势"
profile: product-intel
depth: standard
expand_round2: true
platforms: [github, hn, v2ex, reddit, youtube, bilibili, zhihu]
required_platforms: [github, hn, bilibili]
constraints:
  published_within: "14d"
  sort: popular
  limit_per_platform: 8
facets:
  - id: primary_product
    role: discovery
    terms:
      en: ["Cursor vs Claude Code", "Claude Code MCP"]
      zh: ["Cursor 对比 Claude Code"]
  - id: friction_and_switching
    role: counter
    terms:
      en: ["Claude Code usage limit bug", "Cursor pricing alternative"]
      zh: ["Cursor 额度消耗太快", "Claude Code 避坑"]
    platforms: [hn, reddit, v2ex, zhihu, bilibili]
EOF
```

### 6. Raw Comment & Issue Pain-Point Clustering (`discussions`)
Always distinguish `raw_comments` (actual user quotes) from `provider_digest`.
```bash
# Mine top discussable items from a completed run (Bilibili, HN, V2EX, GitHub Open Issues + OpenCLI when online)
omnireach discussions --run <run_id> --top 5 --limit 20

# Or inspect specific URLs directly
omnireach discussions --url "https://github.com/anthropics/claude-code" --url "https://news.ycombinator.com/item?id=51093851"
```

### 7. Cross-Time Snapshot Diff (`diff`)
Track what changed between last week's run and today's run (new origins, dropped items, star/view spikes, new entrants, conclusion transitions):
```bash
omnireach diff <earlier_run_id> <later_run_id>
```

### 8. Incremental Watchlist Monitoring (`watch`) & Checkpoint Resume (`resume` / `fill-gaps`)
```bash
omnireach watch add --platform youtube --actor "@NateHerk" --threshold 2.5 --lookback-days 14
omnireach watch check
omnireach resume <run_id> --explain
omnireach fill-gaps <run_id> --wake-browser
```

## Non-Negotiable Guardrails
- **Paid API hard lock**: Never pass `--allow-paid` without explicit user authorization and an explicit `--max-cost-usd` or `--max-cost-cny` ceiling.
- **Anti-false-blue-ocean**: Never claim a domestic blue ocean if `assessment.conclusion_status == "insufficient_evidence"` or required channels show `blindspot_skipped`.
- **Material rail isolation**: `xiaoyuzhou` podcasts carry `evidence_role: material` and must never be counted as mass demand volume.
- **Commercial compliance**: Pass `--commercial` when collecting data for commercial distribution (`AIHOT` auto-skips as `LICENSE_SKIPPED`).
