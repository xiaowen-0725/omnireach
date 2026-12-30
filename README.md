# OmniReach v3.0 (Phase 1 + Phase 2)

**Universal Multi-Source Intelligence Router, Platform-Native Query Dialect Compiler, Trends Expander, Watchlist Monitor, and Provenance-Calibrated Evidence Fusion CLI + Agent Skill.**

OmniReach does **not** reinvent platform scrapers. Instead, it orchestrates your existing local CLIs (`gh`, `bili`, `yt-dlp`, `twitter`, `opencli`, `mcporter/exa`, `wx-downloader`), interactive browser gears (`OpenCLI` Chrome Bridge & `EGO-Browser` isolated `TaskSpace`), curated meta-aggregators (`AIHOT`, `今日热榜 Tophub`, `DailyHot`), and optional API/MCP/Broker gateways (`RedFox 红狐`, `GUAIKEI 怪客`, `DataXAPI`, `Monid`, `Glasser`, `Tavily`, `Bocha`, `Metaso`, `GNews`), turning fragmented tools into a deterministic, fault-tolerant research engine across **17 platforms**.

## Capabilities & Architecture

1. **Zero-Daemon, Zero-LLM, Pure Python 3.11+ Stdlib Kernel**:
   - Single transactional WAL SQLite database (`~/.local/state/omnireach/state.sqlite`) for capability-scoped circuit breakers, sliding-window rate groups, atomic `USD/CNY` & `per_duration_10s` quota reservations, ETag validators, 30-post rolling author baselines, run checkpoints, and Watchlist cursors.
   - Disposable response & drift cache (`~/.cache/omnireach/`).
2. **17 Platforms × 25 Providers Across Four Decoupled Knowledge Packs (`knowledge/`)**:
   - **Flagship & Global**: `x`, `github`, `hn`, `youtube` (`yt-dlp` weekly `sp=CAMSAggD`), `reddit`, `web_global`, `v2ex`.
   - **Chinese Social & Content**: `bilibili` (view/fan calibration + comments), `xiaohongshu`, `wechat_mp` (weekly publisher density), `wechat_channels` (embedded card bridge + `wx-downloader` + RedFox `shipinhao/mcp`), `douyin` (64-bit Snowflake ID timestamp decoder + actor density), `zhihu`, `weibo`, `xiaoyuzhou` (`MATERIAL` rail excluded from demand).
   - **Meta-Aggregators (with `aggregator_unwrap`)**: `aihot` (`aihot.news` OpenAPI v1 gzip+ETag) & `tophub` (`tophubdata.com` / `DailyHot` / `EGO-Browser` DOM recipe).
3. **Closed-Loop `M4 ↔ M5` Semantic Validation & Broker Gateway**:
   - Millisecond `127.0.0.1:19825/status` (`X-OpenCLI: 1`) preflight probe avoids 180s browser hangs.
   - Catches false-200 login walls (`AUTH_REQUIRED`), anti-bot pages (`FALSE_200_BLOCK`), schema changes (`PARSE_DRIFT`), and out-of-window results (`FILTER_MISMATCH`) per attempt.
   - Broker Gateways (`Monid` / `Glasser`) execute two-step `/quote` preflight + `Idempotency-Key` protection before metered `/execute`.
4. **Trends Autocomplete & Bounded Round-2 Expansion (`suggest` / `--expand`)**:
   - Zero-key multi-platform suggestion harvesting across Bilibili, YouTube, Google, Baidu, and Google Trends RSS with automatic pain/comparison/tutorial intent tagging and strictly bounded (`max 2` terms) Round-2 sweeps.
5. **Watchlist Incremental Monitoring (`watch`)**:
   - Monitors target creators/repos (`x`, `github`, `youtube`, `xiaohongshu`, `douyin`), refreshes rolling median baselines, and detects **`NEW_ITEM`**, **`UPDATED_ITEM`**, and old-post **`SIGNAL_CROSSED` (旧帖翻红)** alerts within `lookback_days`.
6. **Four-Layer Evidence Fusion & Anti-False-Blue-Ocean Gate (`M6`)**:
   - **Max-Variant RRF**, `origin_id` provenance merging, platform-specific signal calibration, and fixed `required_platforms` coverage denominator blocking false blue-ocean claims when required channels are offline/auth-gated.

## Quick Start

```bash
# 1. Inspect 17-platform readiness matrix & dormant key slots (read-only)
./bin/omnireach status --matrix

# 2. Fetch live multi-platform hot rankings & unwrapped meta-aggregator boards
./bin/omnireach hot --platforms aihot,hn,github,v2ex --limit 8

# 3. Harvest zero-key autocomplete pain queries & Google Trends
./bin/omnireach suggest "AI写周报" --sources bilibili,youtube,google,baidu,trends

# 4. Run cross-language multi-platform search with bounded Round-2 expansion
./bin/omnireach search "Claude Code MCP" --profile creator-topic --time 7d --expand --explain

# 5. Manage incremental Watchlist monitoring (detects NEW_ITEM + old-post SIGNAL_CROSSED)
./bin/omnireach watch add --platform github --actor anthropics --threshold 3.0
./bin/omnireach watch check

# 6. Resume partial runs without re-running completed platforms
./bin/omnireach resume <run_id> --explain

# 7. Run all 52 offline golden benchmark tests (zero warnings)
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
```
