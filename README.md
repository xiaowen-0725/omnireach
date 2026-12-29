# OmniReach v3.0

**Universal Multi-Source Intelligence Router, Platform-Native Query Dialect Compiler, and Provenance-Calibrated Evidence Fusion CLI + Agent Skill.**

OmniReach does **not** reinvent platform scrapers. Instead, it sits above your existing local CLIs (`gh`, `bili`, `twitter`, `opencli`, `mcporter/exa`), interactive browser gears (`OpenCLI` Chrome Bridge & `EGO-Browser` isolated `TaskSpace`), curated vertical aggregators (`AIHOT`), and optional API/MCP gateways (`RedFox 红狐`, `GUAIKEI 怪客`, `DataXAPI`, `Monid`, `Glasser`, `Tavily`, `Bocha`, `Metaso`, `GNews`), turning fragmented tools into a deterministic, fault-tolerant research engine.

## Architectural Highlights (v3.0)

1. **Zero-Daemon, Zero-LLM, Pure Python 3.11+ Stdlib Kernel**:
   - Single transactional WAL SQLite database (`~/.local/state/omnireach/state.sqlite`) for capability-scoped circuit breakers, sliding-window rate groups, atomic `USD/CNY` & `per_duration_10s` quota reservations, ETag validators, 30-post author baselines, and watchlist event cursors.
   - Disposable response & drift cache (`~/.cache/omnireach/`).
2. **Four Decoupled Declarative Knowledge Packs (`knowledge/`)**:
   - `profiles/`: Research methodology lenses (`creator-topic`, `product-intel`, `tech-radar`, `investor-pulse`) locking required-platform denominators before execution.
   - `lexicons/`: 8-relation concept expansion (`CROSS_LANG`, `ALIAS`, `PAIN`, `ENTITY`, `NEGATIVE`) + deterministic daily word rotation.
   - `platforms/`: Multi-track parallel retrieval (`KEYWORD_SEARCH`, `TIME_SLICE`, `RANKING_SCAN`, `ENTITY_SCAN`) + per-platform degraded-term skips (e.g., Bilibili's 5 noisy task words).
   - `providers/`: 12 zero-key local/public providers + 10 dormant key-gated enhancement slots (`0ms` silent when unconfigured; auto-lit when env keys exist).
3. **Endpoint-Level Dialect Compiler (`M3`)**:
   - Compiles abstract constraints into exact endpoint syntax (`x_web_graphql` `min_faves: -filter:replies` vs `x_api_v2` `min_likes: -is:reply`, GitHub `TIME_SLICE` `--created ">DATE"`, Tavily `include_domains`, AIHOT window truncation reporting).
4. **Closed-Loop `M4 ↔ M5` Semantic Validation & Escalation**:
   - Millisecond `127.0.0.1:19825/status` (`X-OpenCLI: 1`) preflight probe avoids 180s browser hangs.
   - Catches false-200 login walls (`AUTH_REQUIRED`), anti-bot pages (`FALSE_200_BLOCK`), schema changes (`PARSE_DRIFT`), and out-of-window results (`FILTER_MISMATCH`) **per attempt**, escalating immediately to fallback gears.
5. **Four-Layer Evidence Fusion & Anti-False-Blue-Ocean Gate (`M6`)**:
   - **Max-Variant RRF** prevents synonym ballot-stuffing inside a single index.
   - **Provenance Unwrapping**: Meta-aggregators (`AIHOT`) unwrap to original URLs & `origin_id` while retaining `Observation` endorsements — 1 article across 5 engines counts as `1` `independent_origins`.
   - **Platform-Specific Signal Calibration**: Bilibili `view_fan_ratio` (with `<100` `low_follower_denominator` & `evergreen_long_tail` guards), Xiaohongshu/X 30-post author median ratio (strictly `None` when baseline missing), Douyin actor density, WeChat MP weekly publisher density (`reads=None` unless verified), and GitHub clone/spam cluster demotion.
   - **Required-Coverage Denominator Gate**: Never misclassifies a skipped/offline channel as `"0 domestic competition (blue ocean)"`.

## Quick Start

```bash
# 1. Inspect channel readiness matrix & unlockable dormant slots (strictly read-only)
./bin/omnireach status --matrix

# 2. Fetch live multi-platform hot rankings & AIHOT trending clusters
./bin/omnireach hot --platforms aihot,hn,github --limit 8

# 3. Run cross-language & multi-platform topic search with execution trace
./bin/omnireach search "Claude Code MCP" --profile creator-topic --time 7d --explain

# 4. Execute structured multi-facet QueryIR (JSON / YAML / Markdown output)
./bin/omnireach run --intent query_intent.yaml -f md --explain

# 5. Run the 33 offline golden contract & search-quality benchmark tests
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
```
