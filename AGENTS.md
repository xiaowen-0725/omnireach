# AGENTS.md

Instructions for coding agents working in this repository.

## Project Overview

OmniReach is a local multi-source search router, query dialect compiler, and evidence fusion CLI (`omnireach`) packaged with an agent skill (`skills/omnireach/SKILL.md`).

- Runtime: Python 3.11+ standard library only (`dependencies = []` in `pyproject.toml`). Do not add third-party runtime dependencies unless the user explicitly asks for them.
- Kernel boundary: `src/omnireach/` performs deterministic routing, parsing, validation, and scoring. Do not add LLM calls inside the kernel.
- Entry points: `bin/omnireach` (resolves symlinks via `os.path.realpath`) and `src/omnireach/cli.py`.
- Local persistence: WAL SQLite at `~/.local/state/omnireach/state.sqlite` and HTTP/ETag cache at `~/.cache/omnireach/`. Tests must pass isolated temporary directories to `StateStore` and `KnowledgeBase`.

## Repository Layout

| Path | Role |
| --- | --- |
| `src/omnireach/cli.py` | CLI subcommands (`search`, `run`, `hot`, `status`, `explain`, `fill-gaps`, `resume`, `suggest`, `watch`, `discussions`, `diff`, `profiles`) and Markdown/JSON/YAML rendering. |
| `src/omnireach/models.py` | Typed contracts (`QueryIR`, `CompiledRoute`, `EvidenceItem`, `AttemptRecord`, `EvidenceEnvelope`) and numeric/string clamping helpers. |
| `src/omnireach/planner.py` | Loads YAML registries from `knowledge/`, expands lexicon terms, and selects profile contracts. |
| `src/omnireach/compiler.py` | Compiles `QueryIR` into platform-native query strings, endpoint params, and constraint fulfillment reports. |
| `src/omnireach/runtime.py` | Two-lane executor (parallel fast tracks in Lane A, paced serial browser tracks in Lane B), HTTP transport, OpenCLI bridge probe (`127.0.0.1:19825` with `X-OpenCLI: 1`), and checkpoint resume. |
| `src/omnireach/hygiene.py` | URL canonicalization (`xsec_token` kept in `fetch_url`, stripped in `canonical_url`), Douyin 64-bit Snowflake timestamp decoding, prompt-injection stripping, and false-200 detection. |
| `src/omnireach/state.py` | WAL SQLite store for capability cooldowns, sliding-window rate limits, atomic quota reservations, ETag cache, author baselines, watchlists, and saved runs. |
| `src/omnireach/fusion.py` | Four-layer evidence fusion: max-variant RRF, provenance deduplication, platform signal calibration, spam/matrix demotion, and anti-false-blue-ocean assessment. |
| `src/omnireach/adapters/` | Provider adapters (`browser_gear.py`, `declarative.py`, `bilibili_adapter.py`, `github_adapter.py`, `hn_adapter.py`, `x_adapter.py`, `xhs_adapter.py`, `douyin_adapter.py`, `youtube_adapter.py`, `tophub_adapter.py`, `wechat_adapter.py`, `wechat_channels_adapter.py`, `social_extra_adapter.py`) registered in `adapters/__init__.py`. |
| `src/omnireach/discussions.py` | Raw comment and GitHub issue fetching and deterministic pain-point clustering. |
| `src/omnireach/snapshot_diff.py` | Compares two saved `run_id` snapshots for new/dropped origins, metric surges, and coverage changes. |
| `src/omnireach/trends.py` | Zero-key autocomplete (`bilibili`, `baidu`, `youtube`, `google`), Google Trends RSS, and bounded Round-2 expansion. |
| `src/omnireach/watchlist.py` | Incremental creator/repo monitoring emitting `NEW_ITEM`, `UPDATED_ITEM`, and old-post `SIGNAL_CROSSED`. |
| `knowledge/` | Declarative YAML definitions for 17 `platforms`, 25 `providers`, 4 `profiles`, and 4 `lexicons`. |
| `skills/omnireach/SKILL.md` | Agent-facing command playbook symlinked by `scripts/install_skill.sh`. |
| `tests/` | Offline unit, benchmark, and adversarial regression tests (`test_golden_benchmark.py`, `test_redteam_stress.py`). |

## Hard Invariants

Preserve these contracts across all edits:

1. Paid spending lock: untrusted `intent` YAML and JSON files must never authorize paid calls (`cli.py` overrides `intent.allow_paid` from CLI flags). Tier-3 providers execute only when `--allow-paid` is passed together with a finite positive `--max-cost-usd` or `--max-cost-cny` ceiling. Reject `NaN`, `Inf`, and negative unit prices in `StateStore.estimate_operation_cost` and `reserve_quota`.
2. Read-only diagnostics: `omnireach status` and `omnireach profiles` must stay strictly read-only. Gap filling and browser wake belong only to `fill-gaps`, `resume`, or explicit flags on `search` and `run`.
3. SSRF and payload bounds: `HttpTransport` must block `file://`, metadata hosts, and private IPs except explicit localhost bridges, and enforce the 5 MB response cap. Author enrichment in `browser_gear.py` must validate Xiaohongshu hex IDs (`_XHS_AUTHOR_ID_RE`) and Douyin video URLs (`_DOUYIN_VIDEO_URL_RE`) before navigation.
4. Metric honesty and anti-false-blue-ocean: keep missing metrics as `None`; never substitute `0` or fabricate `likes/1` ratios. Compute `author_median_ratio` only when `sample_size >= 5` and `median > 0`, and `like_fan_ratio` only when verified `followers > 0`. Never emit a verified blue ocean when any required platform is `blindspot_skipped`.
5. Browser and anti-bot boundaries: never attempt to solve or bypass CAPTCHAs or login walls; report `AUTH_REQUIRED` or `FALSE_200_BLOCK`. Close every EGO-Browser `TaskSpace` created by `browser_gear.py` in a `finally` block via `_finish_ego_space`. Do not launch `ego-lite` unless it is already running or `--wake-browser` is passed.
6. Non-poisoning status separation: `ENV_OFFLINE`, `FILTER_MISMATCH`, and `QUOTA_HALTED` must not write persistent 24h provider cooldowns to `state.sqlite` or increment the consecutive browser failure counter in `runtime.py`.
7. Commercial license compliance: when `--commercial` is set, skip providers with `license_scope: non_commercial_only` (such as `aihot`) and record `LICENSE_SKIPPED`.
8. Cross-domain query hygiene: in `compiler.py`, prepend `"AI "` on Chinese short-query dialects (`xhs_short`, `douyin_short`, `bilibili_cli`) only when `_AI_CONTEXT_RE` matches the intent. Keep non-AI queries unchanged, and match English tokens on word boundaries so substrings like `Tailwind` or `Detail` do not trigger the prefix.
9. Subprocess and SQLite safety: invoke subprocesses with argument lists (`shell=False`) and sanitize untrusted query strings with `sanitize_cli_query`. Use parameterized queries inside `_tx(immediate=True)` for SQLite writes, and shut down Lane-A timeout pools with `wait=False`.

## Common Changes

- To add a provider, create `knowledge/providers/<provider_id>.yaml`, reference it in the target track chains under `knowledge/platforms/<platform>.yaml`, and either use `run_declarative_provider` or register an adapter in `src/omnireach/adapters/__init__.py`.
- To add a profile or lexicon, drop a YAML file into `knowledge/profiles/` or `knowledge/lexicons/`; `KnowledgeBase` loads every `.yaml` file in those directories automatically.
- To update the agent skill, edit `skills/omnireach/SKILL.md` without machine-specific absolute paths. Running `./scripts/install_skill.sh` symlinks `skills/omnireach` into `~/.agents/skills/omnireach` and `~/.claude/skills/omnireach`, and links `bin/omnireach` to `~/.local/bin/omnireach`.
- Keep tests offline and deterministic (`FIXED_NOW`, mocked HTTP and subprocesses). Add regression cases to `tests/test_redteam_stress.py` or `tests/test_golden_benchmark.py`.

## Verification Before Commit

Run the full test suite with warnings treated as errors:

```bash
PYTHONPATH=src python3 -W error -m unittest discover -s tests -v
```

Check read-only CLI health after changing registries or CLI wiring:

```bash
./bin/omnireach status --matrix
./bin/omnireach profiles
```

Before pushing to a public remote, confirm no personal paths, API keys, cookies, or local SQLite databases are staged.
