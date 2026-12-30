"""Phase 2 Watchlist Incremental Monitoring Engine (detects NEW_ITEM, UPDATED_ITEM, and old-post SIGNAL_CROSSED)."""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from omnireach.adapters.common import build_evidence_item, run_cli_json
from omnireach.adapters.youtube_adapter import fetch_youtube_channel_videos
from omnireach.hygiene import within_time_window
from omnireach.models import EvidenceGrade, EvidenceItem
from omnireach.runtime import HttpTransport
from omnireach.state import StateStore


def _fetch_github_actor_repos(actor: str, limit: int = 25) -> tuple[list[EvidenceItem], str]:
    cmd = [
        "gh",
        "repo",
        "list",
        actor,
        "--limit",
        str(min(30, limit)),
        "--json",
        "nameWithOwner,stargazerCount,forkCount,description,createdAt,updatedAt,url",
    ]
    code, _raw, parsed = run_cli_json(cmd, timeout=18.0)
    if code != 0 or not isinstance(parsed, list):
        return [], "stars"
    items: list[EvidenceItem] = []
    for r in parsed:
        if not isinstance(r, dict):
            continue
        full = str(r.get("nameWithOwner") or "")
        url = str(r.get("url") or (f"https://github.com/{full}" if full else ""))
        if not full:
            continue
        items.append(
            build_evidence_item(
                platform="github",
                url=url,
                title=full,
                excerpt=str(r.get("description") or ""),
                native_id=full.lower(),
                author_handle=actor,
                author_name=actor,
                published_at=r.get("createdAt") or r.get("updatedAt"),
                raw_metrics={
                    "stars": r.get("stargazerCount"),
                    "forks": r.get("forkCount"),
                },
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return items, "stars"


def _fetch_x_actor_posts(actor: str, limit: int = 15) -> tuple[list[EvidenceItem], str]:
    handle = actor.lstrip("@")
    code, _raw, parsed = run_cli_json(["twitter", "user-posts", handle, "-n", str(min(15, limit)), "--json"], timeout=25.0)
    if code != 0 or not isinstance(parsed, dict) or not isinstance(parsed.get("data"), list):
        return [], "likes"
    items: list[EvidenceItem] = []
    for p in parsed["data"]:
        if not isinstance(p, dict) or p.get("isRetweet"):
            continue
        tid = str(p.get("id") or "")
        txt = str(p.get("text") or "")
        m = p.get("metrics") if isinstance(p.get("metrics"), dict) else {}
        if not tid and not txt:
            continue
        items.append(
            build_evidence_item(
                platform="x",
                url=f"https://x.com/{handle}/status/{tid}" if tid else f"https://x.com/{handle}",
                title=txt[:140],
                excerpt=txt,
                native_id=tid or None,
                author_handle=handle,
                author_name=handle,
                published_at=p.get("createdAtISO"),
                raw_metrics={
                    "likes": m.get("likes"),
                    "views": m.get("views"),
                    "saves": m.get("bookmarks"),
                },
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return items, "likes"


def _fetch_youtube_actor_videos(actor: str, limit: int = 25) -> tuple[list[EvidenceItem], str]:
    return fetch_youtube_channel_videos(actor, limit=limit), "views"


def _fetch_opencli_actor_posts(platform: str, actor: str, limit: int = 25) -> tuple[list[EvidenceItem], str]:
    site_map = {"xiaohongshu": ["opencli", "xiaohongshu", "user", actor, "-f", "json"], "douyin": ["opencli", "douyin", "user-videos", actor, "-f", "json"]}
    cmd = site_map.get(platform)
    if not cmd:
        return [], "likes"
    code, _raw, parsed = run_cli_json(cmd, timeout=22.0)
    if code != 0:
        return [], "likes"
    rows = parsed.get("data") if isinstance(parsed, dict) and isinstance(parsed.get("data"), list) else (parsed if isinstance(parsed, list) else [])
    items: list[EvidenceItem] = []
    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        nid = str(r.get("id") or r.get("note_id") or r.get("aweme_id") or "")
        title = str(r.get("title") or r.get("desc") or "")
        url = str(r.get("url") or "")
        if not title and not url:
            continue
        items.append(
            build_evidence_item(
                platform=platform,
                url=url or f"https://{platform}.local/{nid}",
                title=title[:140],
                excerpt=title,
                native_id=nid or None,
                author_id=actor,
                author_name=actor,
                published_at=r.get("time") or r.get("create_time") or r.get("published_at"),
                raw_metrics={"likes": r.get("likes") or r.get("liked_count") or r.get("digg_count")},
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return items, "likes"


class WatchlistEngine:
    """Monitors creators/accounts incrementally and raises NEW_ITEM, UPDATED_ITEM, and SIGNAL_CROSSED alerts."""

    def __init__(
        self,
        state: StateStore,
        http: HttpTransport | None = None,
        fetchers: dict[str, Callable[[str, int], tuple[list[EvidenceItem], str]]] | None = None,
    ):
        self.state = state
        self.http = http or HttpTransport(state)
        self.fetchers = fetchers or {
            "github": _fetch_github_actor_repos,
            "x": _fetch_x_actor_posts,
            "youtube": _fetch_youtube_actor_videos,
            "xiaohongshu": lambda a, l: _fetch_opencli_actor_posts("xiaohongshu", a, l),
            "douyin": lambda a, l: _fetch_opencli_actor_posts("douyin", a, l),
        }

    def check_targets(
        self,
        watch_id: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        targets = self.state.list_watch_targets(watch_id=watch_id)
        ref = now or datetime.now(timezone.utc)
        results: list[dict[str, Any]] = []
        total_alerts = 0

        for t in targets:
            plat = str(t["platform"])
            actor = str(t["actor_id"])
            threshold = float(t["threshold_ratio"])
            lookback_days = int(t["lookback_days"])
            fetcher = self.fetchers.get(plat)
            if not fetcher:
                results.append(
                    {
                        "watch_id": t["watch_id"],
                        "platform": plat,
                        "actor_id": actor,
                        "status": "unsupported_platform",
                        "events": [],
                    }
                )
                continue

            try:
                items, metric_name = fetcher(actor, 30)
            except Exception as exc:
                results.append(
                    {
                        "watch_id": t["watch_id"],
                        "platform": plat,
                        "actor_id": actor,
                        "display_label": t["display_label"],
                        "status": "fetch_error",
                        "error": str(exc)[:200],
                        "scanned_items": 0,
                        "events": [],
                    }
                )
                continue
            vals = [
                float(it.metrics.get(metric_name))
                for it in items
                if it.metrics.get(metric_name) is not None
            ]
            baseline_median: float | None = None
            sample_n = len(vals)
            if sample_n >= 5:
                baseline_median = float(statistics.median(vals))
                self.state.save_entity_baseline(plat, actor, metric_name, baseline_median, sample_n)
            else:
                cached = self.state.get_entity_baseline(plat, actor, max_age_days=30)
                if cached:
                    baseline_median, sample_n = cached

            events_out: list[dict[str, Any]] = []
            lookback_win = f"{lookback_days}d"

            for it in items:
                # Monitor items inside lookback window OR items with unknown timestamp
                in_win = within_time_window(it.published_at, lookback_win, now=ref)
                if in_win is False:
                    continue
                m_val = float(it.metrics[metric_name]) if it.metrics.get(metric_name) is not None else None
                ratio: float | None = None
                is_outlier = False
                if m_val is not None and baseline_median is not None and baseline_median > 0:
                    ratio = round(m_val / baseline_median, 2)
                    is_outlier = ratio >= threshold

                ev_types = self.state.evaluate_and_commit_watch_item(
                    platform=plat,
                    actor_id=actor,
                    item_id=it.origin_id or it.item_id,
                    published_at=it.published_at,
                    metric_val=m_val,
                    is_outlier_now=is_outlier,
                )
                if ev_types:
                    events_out.append(
                        {
                            "event_types": ev_types,
                            "item_id": it.origin_id or it.item_id,
                            "title": it.title,
                            "url": it.canonical_url,
                            "published_at": it.published_at,
                            "metric_name": metric_name,
                            "metric_value": m_val,
                            "baseline_median": baseline_median,
                            "ratio": ratio,
                        }
                    )

            # Put SIGNAL_CROSSED (old-post breakout alerts) right at the top!
            events_out.sort(key=lambda e: (1 if "SIGNAL_CROSSED" in e["event_types"] else 0, e["ratio"] or 0.0), reverse=True)
            total_alerts += len(events_out)
            self.state.touch_watch_checked(t["watch_id"])
            results.append(
                {
                    "watch_id": t["watch_id"],
                    "platform": plat,
                    "actor_id": actor,
                    "display_label": t["display_label"],
                    "threshold_ratio": threshold,
                    "lookback_days": lookback_days,
                    "status": "checked",
                    "scanned_items": len(items),
                    "metric_name": metric_name,
                    "baseline_median": baseline_median,
                    "baseline_sample_size": sample_n,
                    "events": events_out,
                }
            )

        return {
            "checked_at": ref.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "targets_checked": len(results),
            "total_events": total_alerts,
            "results": results,
        }
