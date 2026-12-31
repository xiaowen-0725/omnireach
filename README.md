# OmniReach

OmniReach is a local CLI and agent skill that compiles research queries into platform-native dialects, routes them across 17 platforms through your existing CLIs, browser sessions, public feeds, and optional APIs, and returns deduplicated, provenance-calibrated evidence.

It runs on the Python 3.11+ standard library with zero third-party runtime dependencies and makes no LLM calls inside the engine.

## How Routing Works

Each platform defines ordered fallback chains across four gears. Unconfigured API providers stay dormant at 0 ms overhead until their environment variable is set.

| Gear | Source Type | Examples |
| --- | --- | --- |
| Gear 1 | Local CLIs and public/RSS APIs | `gh`, `bili`, `yt-dlp`, `twitter`, `opencli` public feeds, `mcporter` (Exa), `wx-downloader`, Algolia HN, V2EX, AIHOT, DailyHot |
| Gear 2 | Local Chrome bridge (`127.0.0.1:19825`) | `opencli` logged-in browser bridge (fast 10 ms probe with `X-OpenCLI: 1`) |
| Gear 3 | Isolated browser DOM fallback | `ego-browser` (`ego-lite`) TaskSpace for X, Xiaohongshu, Douyin, WeChat Sogou, and Tophub; auto-closes tabs after each call |
| Gear 4 | Optional freemium and paid APIs | Tavily, Bocha, Metaso, GNews, Tophub API, DataXAPI, RedFox, GUAIKEI, Monid, Glasser |

## Capabilities

| Module | What it does |
| --- | --- |
| 17 Platforms, 25 Providers | Covers `x`, `github`, `hn`, `youtube`, `reddit`, `v2ex`, `web_global`, `bilibili`, `xiaohongshu`, `wechat_mp`, `wechat_channels`, `douyin` (64-bit Snowflake ID timestamp decoding), `zhihu`, `weibo`, `xiaoyuzhou` (material rail), `aihot`, and `tophub` (meta-aggregator unwrapping with ranking observations). |
| Dialect Compiler and 4 Profiles | Compiles constraints into native syntax per endpoint (`x_web_graphql`, `x_api_v2`, `github_gh_cli`, `hn_algolia`, `tavily_api`, `youtube_ytdlp_weekly`, Xiaohongshu native time filters). Ships with `creator-topic`, `product-intel`, `investor-pulse`, and `tech-radar` profiles plus 4 cross-domain lexicons. |
| Provenance Fusion and Calibration | Deduplicates by canonical origin ID (preserving Xiaohongshu `xsec_token` in `fetch_url`), applies max-variant RRF across distinct indexes, calibrates Bilibili `view_fan_ratio`, Xiaohongshu `author_median_ratio` / `like_fan_ratio`, and Douyin `like_fan_ratio`, demotes GitHub clone clusters and social matrix spam, and enforces an anti-false-blue-ocean gate when required platforms are offline. |
| Stage-2 Author Audit (`--enrich-authors`) | On demand, visits top Xiaohongshu and Douyin candidates in one isolated `ego-browser` TaskSpace to fetch follower counts and recent-note medians, caches baselines in SQLite, and computes calibrated breakout ratios. |
| Discussions, Diff, Trends, Watchlist | Mines and clusters raw comments and GitHub issues (`discussions`), diffs two saved runs (`diff`), collects zero-key autocomplete and Google Trends (`suggest` and `--expand`), monitors creators for new posts and old-post breakouts (`watch`), and resumes interrupted runs (`resume`, `fill-gaps`). |
| State and Budget Guardrails | Stores capability-scoped 24h cooldowns, sliding-window rate limits, ETag 304 validators, author baselines, and atomic quota reservations in `~/.local/state/omnireach/state.sqlite` (WAL mode). |

## Requirements and Installation

- Python 3.11 or newer.
- Optional local tools depending on which free channels you want active: `gh`, `bili`, `yt-dlp`, `twitter`, `opencli`, `ego-browser`, `mcporter`, `wx-downloader`.

Mount the global skill (`~/.agents/skills/omnireach`, `~/.claude/skills/omnireach`) and link `omnireach` into `~/.local/bin/omnireach`:

```bash
./scripts/install_skill.sh
```

You can also run the CLI directly from the repository without installing:

```bash
./bin/omnireach status --matrix
```

## Quick Start

```bash
# Inspect platform readiness matrix, cooldowns, dormant slots, and profiles (read-only)
omnireach status --matrix
omnireach profiles

# Multi-platform hot rankings and zero-key autocomplete pain mining
omnireach hot --platforms aihot,hn,github,v2ex --limit 10
omnireach suggest "AI写周报" --sources bilibili,baidu,youtube,google,trends --geo US

# Search with bounded 2nd-round expansion
omnireach search "Cursor" --profile product-intel --time 14d --expand --explain

# Low-follower breakout search with Stage-2 follower and median audit
omnireach search "AI" --platforms xiaohongshu,douyin,bilibili --time 24h --enrich-authors --enrich-limit 8 --explain

# Run a structured multi-facet QueryIR YAML from stdin
omnireach run --intent - -f md --explain <<'EOF'
objective: "Compare Cursor and Claude Code pricing friction and switching trends"
profile: product-intel
depth: standard
platforms: [github, hn, v2ex, reddit, bilibili]
required_platforms: [github, hn, bilibili]
constraints:
  published_within: "14d"
  sort: popular
  limit_per_platform: 8
facets:
  - id: primary
    role: discovery
    terms:
      en: ["Cursor vs Claude Code"]
      zh: ["Cursor 对比 Claude Code"]
  - id: friction
    role: counter
    terms:
      en: ["Claude Code usage limit", "Cursor pricing alternative"]
      zh: ["Cursor 额度", "Claude Code 避坑"]
EOF

# Mine raw comments and GitHub open issues
omnireach discussions --url "https://github.com/anthropics/claude-code" --limit 20
omnireach discussions --run <run_id> --top 5

# Compare two saved runs, resume partial runs, or track creators
omnireach diff <before_run_id> <after_run_id>
omnireach resume <run_id> --explain
omnireach fill-gaps <run_id> --wake-browser
omnireach watch add --platform youtube --actor "@NateHerk" --threshold 2.5 --lookback-days 14
omnireach watch check
```

## Optional Providers and Spend Controls

Set any of these environment variables to activate its corresponding provider; unset providers are skipped automatically:

| Tier | Environment Variables | Coverage |
| --- | --- | --- |
| Tier 0 (Self-hosted) | `DAILYHOT_BASE_URL` | Weibo, Zhihu, Bilibili, Douyin hot boards |
| Tier 2 (Freemium) | `TAVILY_API_KEY`, `BOCHA_API_KEY`, `METASO_API_KEY`, `GNEWS_API_KEY`, `TOPHUB_API_KEY`, `DATAXAPI_KEY` | Global web, X, WeChat MP, WeChat Channels, Xiaohongshu, Douyin, Weibo, Zhihu |
| Tier 3 (Paid) | `REDFOX_API_KEY`, `GUAIKEI_API_TOKEN`, `MONID_API_KEY`, `GLASSER_API_KEY` | Multi-platform Chinese and global social data |

Safety gates enforced by the CLI:

- Paid Tier-3 providers execute only when `--allow-paid` is passed together with a finite positive `--max-cost-usd` or `--max-cost-cny` ceiling. Intent YAML and JSON files cannot authorize paid spending.
- Pass `--commercial` when collecting data for commercial distribution to skip providers marked `non_commercial_only` (currently `aihot`).
- Pass `--no-browser` to skip Gear 2 and Gear 3 browser channels and run only CLI and API providers.

## Testing

Run the full offline benchmark and red-team regression suite (92 tests):

```bash
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
```

## License

MIT
