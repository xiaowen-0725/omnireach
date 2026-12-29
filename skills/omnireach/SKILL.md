---
name: omnireach
description: Universal multi-source search router, platform-native query dialect compiler, and provenance-calibrated evidence fusion CLI (OmniReach v3.0). Use when researching topics across X/Twitter, GitHub, Hacker News, Bilibili, Xiaohongshu, WeChat MP (公众号), Douyin, AIHOT, and global web — especially for creator topic discovery (自媒体选题/蓝海挖掘), product pain-point mining, tech radar, and multi-platform cross-verification.
---

# OmniReach v3.0 — Multi-Source Intelligence Skill

OmniReach (`omnireach`) is a zero-LLM, zero-daemon local orchestrator that compiles your research intent into platform-native query dialects, executes parallel + fallback gears across local CLIs, browser bridges (`OpenCLI` / `EGO-Browser`), curated hubs (`AIHOT`), and optional API slots, validates semantic health (`M4 ↔ M5`), and outputs provenance-deduplicated, platform-calibrated evidence (`EvidenceEnvelope`).

## Core Commands

Always prefer invoking `/Users/zhoujw/develop/github/omnireach/bin/omnireach`:

### 1. Check Channel Readiness & Dormant Key Slots (Strictly Read-Only)
```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach status --matrix
```

### 2. Multi-Platform Hot Rankings & AIHOT Trending Topics
```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach hot --platforms aihot,hn,github --limit 10
```

### 3. Quick Search (Automatic 8-Relation Lexicon & Dialect Compilation)
```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach search "Claude Code MCP" --profile creator-topic --time 7d --explain
```

### 4. Structured Multi-Facet Agent Research (`QueryIR` Mode — Recommended for Complex Research)
When acting as an AI Agent conducting deep cross-language / creator-topic / product-intel research, construct a structured `QueryIR` YAML or JSON via stdin (`--intent -`) so your exact Chinese pain terms and English source terms route cleanly:

```bash
/Users/zhoujw/develop/github/omnireach/bin/omnireach run --intent - -f md --explain <<'EOF'
objective: "评估 AI 自动整理会议纪要与待办在海外的爆发度及国内自媒体供需缺口"
profile: creator-topic
depth: standard
platforms: [x, github, hn, bilibili, xiaohongshu, wechat_mp, aihot]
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
    platforms: [x, github, hn, aihot]
  - id: domestic_demand
    role: demand
    terms:
      zh: ["会议录音整理太慢", "自动会议纪要"]
    platforms: [bilibili, xiaohongshu]
  - id: domestic_supply
    role: supply
    terms:
      zh: ["AI 会议纪要 工作流"]
    platforms: [wechat_mp, bilibili, xiaohongshu]
EOF
```

### 5. Orthogonal Gap-Filling & Cost Lock Rules
- **Never spend paid API quota silently**: Tier-3 metered providers (`RedFox`, `GUAIKEI`, `Monid`, `Glasser`) are strictly locked unless the user explicitly authorizes `--allow-paid --max-cost-usd <N>` or `--max-cost-cny <N>`.
- **Never fake a blue ocean from blindspots**: Always check `assessment.conclusion_status` and `coverage_ledger`. If `conclusion_status == "insufficient_evidence"`, report which required platforms were `blindspot_skipped` (e.g., `OpenCLI` Chrome Bridge offline) and use `omnireach fill-gaps <run_id>` after waking the browser (`--wake-browser`) or configuring an API key.
- **Commercial compliance**: Add `--commercial` when collecting data for commercial distribution so `non_commercial_only` sources (`AIHOT`) are automatically skipped (`LICENSE_SKIPPED`).
