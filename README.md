# OmniReach v3.0 (Complete: Phase 1 + Phase 2 + Phase 3)

**Universal Multi-Source Intelligence Router, Platform-Native Query Dialect Compiler, Raw Discussion Pain Miner, Snapshot Diff Engine, Trends Expander, Watchlist Monitor, and Provenance-Calibrated Evidence Fusion CLI + Agent Skill.**

OmniReach does **not** reinvent platform scrapers. Instead, it orchestrates your existing local CLIs (`gh`, `bili`, `yt-dlp`, `twitter`, `opencli`, `mcporter/exa`, `wx-downloader`), interactive browser gears (`OpenCLI` Chrome Bridge & `EGO-Browser` isolated `TaskSpace`), curated meta-aggregators (`AIHOT`, `今日热榜 Tophub`, `DailyHot`), and optional API/MCP/Broker gateways (`RedFox 红狐`, `GUAIKEI 怪客`, `DataXAPI`, `Monid`, `Glasser`, `Tavily`, `Bocha`, `Metaso`, `GNews`) across **17 platforms** with **zero third-party Python runtime dependencies** and **zero LLM calls inside the kernel**.

## Full Feature Matrix (Phase 1 + 2 + 3)

| Layer | Capabilities |
| :--- | :--- |
| **M1–M6 Closed-Loop Kernel** | Pure Python 3.11+ stdlib, unified WAL SQLite (`~/.local/state/omnireach/state.sqlite`), disposable cache (`~/.cache/omnireach/`), `gzip/deflate + ETag 304 + GBK/UTF-8` HTTP transport, `10ms` `X-OpenCLI: 1` bridge probe, capability-scoped 24h circuit breakers, `USD/CNY` & `per_duration_10s` budget locks, Broker `/quote` preflight + `Idempotency-Key`. |
| **17 Platforms × 25 Providers** | `x`, `github`, `hn`, `youtube`, `reddit`, `v2ex`, `web_global`, `bilibili`, `xiaohongshu`, `wechat_mp`, `wechat_channels`, `douyin` (64-bit Snowflake ID timestamp decoder), `zhihu`, `weibo`, `xiaoyuzhou` (`MATERIAL` rail), `aihot` & `tophub` (`aggregator_unwrap` + `Observation` endorsement). |
| **4 Cross-Industry Profiles & Lexicons** | `creator-topic` (anti-false-blue-ocean), `product-intel` (auto `COUNTER` facet + `high_friction_opportunity`), `investor-pulse` (bear-case `COUNTER` + `contested_signals`), `tech-radar` (`TIME_SLICE` + engineering discussions) backed by `ai_workplace`, `agent_engineering`, `product_saas`, `investor_macro` lexicons. |
| **Discussion Pain Miner (`discussions`)** | Fetches raw comments/issues across Bilibili, HN Algolia tree, V2EX replies, GitHub top-commented open issues, and OpenCLI-bridged sites; deterministically clusters into 6 pain/demand buckets (`pain_complaint`, `pricing_concern`, `how_to_demand`, `feature_wish`, `alternative_comparison`, `positive_praise`) strictly tagged `raw_comments`. |
| **Snapshot Diff (`diff`)** | Compares any two `run_id` snapshots to report new origins, dropped origins, star/view/like surge `metric_movers`, newly entering actors, coverage shifts, and assessment deltas. |
| **Trends & Watchlist (`suggest`, `watch`)** | Zero-key autocomplete across Bilibili, Baidu, YouTube, Google + Google Trends RSS + bounded Round-2 `--expand` (`max 2` terms); Watchlist incremental alerts (`NEW_ITEM`, `UPDATED_ITEM`, old-post `SIGNAL_CROSSED` breakout). |

## Install Global Skill & CLI Symlink

```bash
./scripts/install_skill.sh
```

## Quick Start

```bash
# Inspect 17-platform matrix & 4 cross-industry profiles (read-only)
omnireach status --matrix
omnireach profiles

# Multi-platform hot rankings & zero-key autocomplete pain mining
omnireach hot --platforms aihot,hn,github,v2ex --limit 8
omnireach suggest "AI写周报" --sources bilibili,baidu,youtube,google,trends

# Cross-industry search with bounded Round-2 expansion & Stage-2 low-fan author audit
omnireach search "Cursor" --profile product-intel --time 14d --expand --explain
omnireach search "AI" --platforms xiaohongshu,douyin,bilibili --time 24h --enrich-authors --enrich-limit 8 --explain

# Deep-dive raw comment & GitHub issue pain clustering
omnireach discussions --url "https://github.com/anthropics/claude-code" --url "https://news.ycombinator.com/item?id=51093851"
omnireach discussions --run <run_id> --top 5

# Cross-time snapshot diff & incremental creator Watchlist
omnireach diff <before_run_id> <after_run_id>
omnireach watch add --platform youtube --actor "@NateHerk" --threshold 2.5
omnireach watch check

# Run all 92 offline golden + red-team stress tests (zero warnings)
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
```
