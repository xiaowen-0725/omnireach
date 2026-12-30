"""Unified WAL SQLite persistent state engine and disposable cache manager."""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from omnireach.models import AttemptStatus


def _utc_now_ts() -> float:
    return time.time()


def _utc_today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _utc_month_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _next_utc_midnight_ts() -> float:
    now = datetime.now(timezone.utc)
    tomorrow = datetime(now.year, now.month, now.day, tzinfo=timezone.utc).timestamp() + 86400
    return tomorrow


class StateStore:
    """Single transactional WAL SQLite database for health, quotas, idempotency, cursors, and runs.

    Persistent state lives in `~/.local/state/omnireach/state.sqlite`.
    Disposable HTTP/CLI response blobs live in `~/.cache/omnireach/responses/`.
    """

    def __init__(self, state_dir: str | Path | None = None, cache_dir: str | Path | None = None):
        env_state = os.environ.get("OMNIREACH_STATE_DIR")
        env_cache = os.environ.get("OMNIREACH_CACHE_DIR")
        self.state_dir = Path(state_dir or env_state or Path.home() / ".local" / "state" / "omnireach")
        self.cache_dir = Path(cache_dir or env_cache or Path.home() / ".cache" / "omnireach")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "responses").mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "drift").mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "state.sqlite"
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def _tx(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS capability_health (
                    health_key TEXT PRIMARY KEY,
                    provider_id TEXT NOT NULL,
                    endpoint_id TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    status TEXT NOT NULL,
                    failure_code TEXT,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    cooldown_until REAL NOT NULL DEFAULT 0,
                    provider_version TEXT,
                    last_error TEXT,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rate_limit_events (
                    group_id TEXT NOT NULL,
                    ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rl_group_ts ON rate_limit_events(group_id, ts);

                CREATE TABLE IF NOT EXISTS quota_ledger (
                    provider_id TEXT NOT NULL,
                    period_key TEXT NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    used_calls INTEGER NOT NULL DEFAULT 0,
                    reserved_calls INTEGER NOT NULL DEFAULT 0,
                    used_cost REAL NOT NULL DEFAULT 0.0,
                    reserved_cost REAL NOT NULL DEFAULT 0.0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (provider_id, period_key)
                );

                CREATE TABLE IF NOT EXISTS quota_reservations (
                    reservation_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    period_key TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    currency TEXT NOT NULL,
                    estimated_cost REAL NOT NULL,
                    actual_cost REAL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    settled_at REAL
                );

                CREATE TABLE IF NOT EXISTS etag_validators (
                    url TEXT PRIMARY KEY,
                    etag TEXT,
                    last_modified TEXT,
                    s_maxage INTEGER NOT NULL DEFAULT 60,
                    cached_at REAL NOT NULL,
                    cache_file TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS entity_baselines (
                    entity_key TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    metric_name TEXT NOT NULL,
                    median_value REAL NOT NULL,
                    sample_size INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watch_targets (
                    watch_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    display_label TEXT NOT NULL,
                    threshold_ratio REAL NOT NULL DEFAULT 3.0,
                    lookback_days INTEGER NOT NULL DEFAULT 14,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    last_checked_at REAL,
                    UNIQUE(platform, actor_id)
                );

                CREATE TABLE IF NOT EXISTS watch_observations (
                    entity_key TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    published_at TEXT,
                    first_seen_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    last_metric REAL,
                    crossed_outlier INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (entity_key, item_id)
                );

                CREATE TABLE IF NOT EXISTS term_performance (
                    perf_key TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    term TEXT NOT NULL,
                    runs_count INTEGER NOT NULL DEFAULT 0,
                    valid_hits_total INTEGER NOT NULL DEFAULT 0,
                    relevant_hits_total INTEGER NOT NULL DEFAULT 0,
                    last_run_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    created_at REAL NOT NULL,
                    profile TEXT NOT NULL,
                    intent_json TEXT NOT NULL,
                    envelope_json TEXT NOT NULL,
                    gaps_json TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                """
            )
        finally:
            conn.close()

    @staticmethod
    def make_health_key(provider_id: str, endpoint_id: str, capability: str, platform: str) -> str:
        return f"{provider_id}:{endpoint_id}:{capability}:{platform}"

    def is_in_cooldown(
        self,
        provider_id: str,
        endpoint_id: str,
        capability: str,
        platform: str,
        current_version: str | None = None,
    ) -> tuple[bool, str | None]:
        hkey = self.make_health_key(provider_id, endpoint_id, capability, platform)
        now = _utc_now_ts()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT status, failure_code, cooldown_until, provider_version FROM capability_health WHERE health_key = ?",
                (hkey,),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return False, None
        # Auto-reset breaker if upstream tool version upgraded
        if current_version and row["provider_version"] and current_version != row["provider_version"]:
            self.clear_cooldown(provider_id, endpoint_id, capability, platform)
            return False, None
        if row["cooldown_until"] > now:
            rem = int(row["cooldown_until"] - now)
            return True, f"{row['failure_code']} (cooldown {rem}s remaining)"
        return False, None

    def clear_cooldown(self, provider_id: str, endpoint_id: str, capability: str, platform: str) -> None:
        hkey = self.make_health_key(provider_id, endpoint_id, capability, platform)
        with self._tx(immediate=True) as conn:
            conn.execute("DELETE FROM capability_health WHERE health_key = ?", (hkey,))

    def record_outcome(
        self,
        provider_id: str,
        endpoint_id: str,
        capability: str,
        platform: str,
        status: str,
        error_detail: str | None = None,
        retry_after_sec: int | None = None,
        provider_version: str | None = None,
    ) -> None:
        # Transient offline or valid empty results must NOT poison persistent health
        if status in (AttemptStatus.ENV_OFFLINE, AttemptStatus.LICENSE_SKIPPED, AttemptStatus.FILTER_MISMATCH):
            return
        hkey = self.make_health_key(provider_id, endpoint_id, capability, platform)
        now = _utc_now_ts()
        with self._tx(immediate=True) as conn:
            if status in (AttemptStatus.VALID_HIT, AttemptStatus.VALID_EMPTY, AttemptStatus.PARTIAL):
                conn.execute(
                    """
                    INSERT INTO capability_health
                        (health_key, provider_id, endpoint_id, capability, platform, status, failure_code,
                         consecutive_failures, cooldown_until, provider_version, last_error, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'healthy', NULL, 0, 0, ?, NULL, ?)
                    ON CONFLICT(health_key) DO UPDATE SET
                        status='healthy', failure_code=NULL, consecutive_failures=0,
                        cooldown_until=0, provider_version=excluded.provider_version,
                        last_error=NULL, updated_at=excluded.updated_at
                    """,
                    (hkey, provider_id, endpoint_id, capability, platform, provider_version, now),
                )
                return

            prev = conn.execute(
                "SELECT consecutive_failures FROM capability_health WHERE health_key = ?", (hkey,)
            ).fetchone()
            fails = (int(prev["consecutive_failures"]) if prev else 0) + 1

            # Determine cooldown TTL by exact failure taxonomy
            ttl = 0.0
            if retry_after_sec and retry_after_sec > 0:
                ttl = float(min(retry_after_sec, 86400))
            elif status == AttemptStatus.AUTH_REQUIRED:
                ttl = 1800.0  # 30m
            elif status == AttemptStatus.FALSE_200_BLOCK:
                ttl = 900.0  # 15m
            elif status == AttemptStatus.RATE_LIMITED:
                ttl = 900.0  # 15m default
            elif status == AttemptStatus.PROTOCOL_BROKEN:
                ttl = 86400.0  # 24h capability-scoped breaker
            elif status == AttemptStatus.PARSE_DRIFT:
                ttl = 43200.0  # 12h
            elif status == AttemptStatus.QUOTA_HALTED:
                ttl = max(60.0, _next_utc_midnight_ts() - now)
            elif status == AttemptStatus.TIMEOUT:
                # Transient first failure gets short backoff; repeated timeouts trip 10m cooldown
                ttl = 30.0 if fails == 1 else 600.0

            conn.execute(
                """
                INSERT INTO capability_health
                    (health_key, provider_id, endpoint_id, capability, platform, status, failure_code,
                     consecutive_failures, cooldown_until, provider_version, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, 'cooldown', ?, ?, ?, ?, ?, ?)
                ON CONFLICT(health_key) DO UPDATE SET
                    status='cooldown', failure_code=excluded.failure_code,
                    consecutive_failures=excluded.consecutive_failures,
                    cooldown_until=excluded.cooldown_until,
                    provider_version=COALESCE(excluded.provider_version, capability_health.provider_version),
                    last_error=excluded.last_error, updated_at=excluded.updated_at
                """,
                (
                    hkey,
                    provider_id,
                    endpoint_id,
                    capability,
                    platform,
                    status,
                    fails,
                    now + ttl,
                    provider_version,
                    (error_detail or "")[:400],
                    now,
                ),
            )

    def check_and_record_rate_group(
        self, group_id: str, max_per_minute: int | None = None, max_per_hour: int | None = None
    ) -> tuple[bool, int]:
        """Sliding-window rate-limit guard across endpoints sharing an IP/key quota (e.g. AIHOT 150/h)."""
        now = _utc_now_ts()
        with self._tx(immediate=True) as conn:
            conn.execute("DELETE FROM rate_limit_events WHERE ts < ?", (now - 3600.0,))
            if max_per_minute:
                c_min = conn.execute(
                    "SELECT COUNT(*) AS c FROM rate_limit_events WHERE group_id = ? AND ts >= ?",
                    (group_id, now - 60.0),
                ).fetchone()["c"]
                if c_min >= max_per_minute:
                    return False, 60
            if max_per_hour:
                c_hr = conn.execute(
                    "SELECT COUNT(*) AS c FROM rate_limit_events WHERE group_id = ? AND ts >= ?",
                    (group_id, now - 3600.0),
                ).fetchone()["c"]
                if c_hr >= max_per_hour:
                    return False, 3600
            conn.execute("INSERT INTO rate_limit_events (group_id, ts) VALUES (?, ?)", (group_id, now))
            return True, 0

    @staticmethod
    def estimate_operation_cost(
        cost_model: dict[str, Any], item_count: int = 1, duration_sec: int | None = None
    ) -> tuple[str, float]:
        """Compute estimated cost supporting per_call, per_item, and per_duration_10s (e.g. GUAIKEI video OCR/ASR)."""
        currency = str(cost_model.get("currency") or "USD").upper()
        unit = str(cost_model.get("unit") or "per_call")
        price_raw = cost_model.get("unit_price")
        try:
            price = float(price_raw if price_raw is not None else 0.0)
        except (ValueError, TypeError):
            return currency, float("nan")
        if not math.isfinite(price) or price < 0.0:
            return currency, float("nan")
        if unit == "per_duration_10s":
            secs = duration_sec if (duration_sec and duration_sec > 0) else int(cost_model.get("default_duration_sec", 300))
            blocks = max(1, (secs + 9) // 10)
            return currency, round(blocks * price, 6)
        if unit == "per_item":
            return currency, round(max(1, item_count) * price, 6)
        return currency, round(price, 6)

    def reserve_quota(
        self,
        run_id: str,
        provider_id: str,
        tier: int,
        quota_policy: dict[str, Any],
        cost_model: dict[str, Any],
        logical_op_fingerprint: str,
        allow_paid: bool,
        max_run_cost_usd: float,
        max_run_cost_cny: float,
        duration_sec: int | None = None,
    ) -> tuple[bool, str | None, str | None]:
        """Atomically check & reserve Tier-2 freemium allowance or Tier-3 paid budget.

        Returns (allowed, reservation_id_or_reason, idempotency_key).
        """
        period_type = str(quota_policy.get("period") or "daily")
        period_key = (
            _utc_today_str()
            if period_type == "daily"
            else (_utc_month_str() if period_type == "monthly" else "lifetime")
        )
        free_cap_calls = quota_policy.get("free_cap_calls")
        free_cap_amount = quota_policy.get("free_cap_amount")
        currency, est_cost = self.estimate_operation_cost(cost_model, duration_sec=duration_sec)
        if not math.isfinite(est_cost) or est_cost < 0.0:
            return False, "invalid_cost_model_negative_or_non_finite", None
        idem_key = hashlib.sha256(f"{run_id}:{provider_id}:{logical_op_fingerprint}".encode("utf-8")).hexdigest()[:32]
        now = _utc_now_ts()

        with self._tx(immediate=True) as conn:
            existing = conn.execute(
                "SELECT reservation_id, status FROM quota_reservations WHERE idempotency_key = ?", (idem_key,)
            ).fetchone()
            if existing:
                return True, str(existing["reservation_id"]), idem_key

            row = conn.execute(
                "SELECT used_calls, reserved_calls, used_cost, reserved_cost FROM quota_ledger WHERE provider_id = ? AND period_key = ?",
                (provider_id, period_key),
            ).fetchone()
            used_calls = int(row["used_calls"]) + int(row["reserved_calls"]) if row else 0
            used_cost = float(row["used_cost"]) + float(row["reserved_cost"]) if row else 0.0

            within_free = False
            if tier == 2:
                calls_ok = (free_cap_calls is None) or (used_calls + 1 <= int(free_cap_calls))
                amt_ok = (free_cap_amount is None) or (used_cost + est_cost <= float(free_cap_amount))
                within_free = calls_ok and amt_ok

            if not within_free:
                if not allow_paid:
                    return False, "paid_not_authorized_or_free_cap_reached", None
                # Check per-run explicit cost ceiling
                run_spent = conn.execute(
                    "SELECT COALESCE(SUM(COALESCE(actual_cost, estimated_cost)), 0.0) AS s FROM quota_reservations WHERE run_id = ? AND currency = ? AND status IN ('reserved', 'settled')",
                    (run_id, currency),
                ).fetchone()["s"]
                ceiling = max_run_cost_cny if currency == "CNY" else max_run_cost_usd
                if not math.isfinite(ceiling) or ceiling <= 0.0 or (float(run_spent) + est_cost > ceiling):
                    return False, f"exceeds_max_cost_{currency.lower()} (est={est_cost}, ceiling={ceiling})", None

            res_id = f"res_{uuid.uuid4().hex[:16]}"
            charge_est = 0.0 if within_free else est_cost
            conn.execute(
                """
                INSERT INTO quota_ledger (provider_id, period_key, currency, used_calls, reserved_calls, used_cost, reserved_cost, updated_at)
                VALUES (?, ?, ?, 0, 1, 0.0, ?, ?)
                ON CONFLICT(provider_id, period_key) DO UPDATE SET
                    reserved_calls = quota_ledger.reserved_calls + 1,
                    reserved_cost = quota_ledger.reserved_cost + excluded.reserved_cost,
                    updated_at = excluded.updated_at
                """,
                (provider_id, period_key, currency, charge_est, now),
            )
            conn.execute(
                """
                INSERT INTO quota_reservations
                    (reservation_id, run_id, provider_id, period_key, idempotency_key, currency, estimated_cost, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'reserved', ?)
                """,
                (res_id, run_id, provider_id, period_key, idem_key, currency, charge_est, now),
            )
            return True, res_id, idem_key

    def settle_reservation(self, reservation_id: str, succeeded: bool, actual_cost: float | None = None) -> None:
        now = _utc_now_ts()
        with self._tx(immediate=True) as conn:
            row = conn.execute(
                "SELECT provider_id, period_key, estimated_cost, status FROM quota_reservations WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
            if not row or row["status"] != "reserved":
                return
            est = float(row["estimated_cost"])
            final_cost = float(actual_cost) if actual_cost is not None else (est if succeeded else 0.0)
            new_status = "settled" if succeeded else "released"
            conn.execute(
                "UPDATE quota_reservations SET status = ?, actual_cost = ?, settled_at = ? WHERE reservation_id = ?",
                (new_status, final_cost, now, reservation_id),
            )
            conn.execute(
                """
                UPDATE quota_ledger SET
                    reserved_calls = MAX(0, reserved_calls - 1),
                    reserved_cost = MAX(0.0, reserved_cost - ?),
                    used_calls = used_calls + ?,
                    used_cost = used_cost + ?,
                    updated_at = ?
                WHERE provider_id = ? AND period_key = ?
                """,
                (est, 1 if succeeded else 0, final_cost, now, row["provider_id"], row["period_key"]),
            )

    def get_etag_entry(self, url: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM etag_validators WHERE url = ?", (url,)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        cfile = Path(row["cache_file"])
        if not cfile.is_file():
            return None
        return dict(row)

    def save_etag_entry(self, url: str, etag: str | None, last_modified: str | None, s_maxage: int, body: bytes) -> None:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        cfile = self.cache_dir / "responses" / f"{digest}.bin"
        cfile.write_bytes(body)
        now = _utc_now_ts()
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO etag_validators (url, etag, last_modified, s_maxage, cached_at, cache_file)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    etag=excluded.etag, last_modified=excluded.last_modified,
                    s_maxage=excluded.s_maxage, cached_at=excluded.cached_at, cache_file=excluded.cache_file
                """,
                (url, etag, last_modified, s_maxage, now, str(cfile)),
            )

    def get_entity_baseline(self, platform: str, actor_id: str, max_age_days: int = 7) -> tuple[float, int] | None:
        ekey = f"{platform}:{actor_id}"
        cutoff = _utc_now_ts() - max_age_days * 86400
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT median_value, sample_size FROM entity_baselines WHERE entity_key = ? AND updated_at >= ?",
                (ekey, cutoff),
            ).fetchone()
        finally:
            conn.close()
        return (float(row["median_value"]), int(row["sample_size"])) if row else None

    def save_entity_baseline(
        self, platform: str, actor_id: str, metric_name: str, median_value: float, sample_size: int
    ) -> None:
        ekey = f"{platform}:{actor_id}"
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO entity_baselines (entity_key, platform, actor_id, metric_name, median_value, sample_size, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entity_key) DO UPDATE SET
                    metric_name=excluded.metric_name, median_value=excluded.median_value,
                    sample_size=excluded.sample_size, updated_at=excluded.updated_at
                """,
                (ekey, platform, actor_id, metric_name, median_value, sample_size, _utc_now_ts()),
            )

    def add_watch_target(
        self,
        platform: str,
        actor_id: str,
        display_label: str | None = None,
        threshold_ratio: float = 3.0,
        lookback_days: int = 14,
    ) -> dict[str, Any]:
        plat = platform.strip().lower()
        actor = actor_id.strip().lstrip("@")
        label = (display_label or actor).strip()
        wid = f"w_{plat}_{hashlib.sha1(f'{plat}:{actor.lower()}'.encode('utf-8')).hexdigest()[:10]}"
        now = _utc_now_ts()
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO watch_targets
                    (watch_id, platform, actor_id, display_label, threshold_ratio, lookback_days, enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(platform, actor_id) DO UPDATE SET
                    display_label=excluded.display_label,
                    threshold_ratio=excluded.threshold_ratio,
                    lookback_days=excluded.lookback_days,
                    enabled=1
                """,
                (wid, plat, actor, label, float(threshold_ratio), int(lookback_days), now),
            )
            row = conn.execute(
                "SELECT * FROM watch_targets WHERE platform = ? AND actor_id = ?", (plat, actor)
            ).fetchone()
        return dict(row) if row else {"watch_id": wid, "platform": plat, "actor_id": actor}

    def list_watch_targets(self, watch_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if watch_id:
                rows = conn.execute(
                    "SELECT * FROM watch_targets WHERE watch_id = ? AND enabled = 1", (watch_id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM watch_targets WHERE enabled = 1 ORDER BY platform, actor_id"
                ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def remove_watch_target(self, watch_id: str) -> bool:
        with self._tx(immediate=True) as conn:
            cur = conn.execute("DELETE FROM watch_targets WHERE watch_id = ?", (watch_id,))
            return cur.rowcount > 0

    def touch_watch_checked(self, watch_id: str) -> None:
        with self._tx(immediate=True) as conn:
            conn.execute("UPDATE watch_targets SET last_checked_at = ? WHERE watch_id = ?", (_utc_now_ts(), watch_id))

    def evaluate_and_commit_watch_item(
        self,
        platform: str,
        actor_id: str,
        item_id: str,
        published_at: str | None,
        metric_val: float | None,
        is_outlier_now: bool,
    ) -> list[str]:
        """Classify watch event (`NEW_ITEM`, `UPDATED_ITEM`, `SIGNAL_CROSSED`) atomically."""
        ekey = f"{platform}:{actor_id}"
        now = _utc_now_ts()
        events: list[str] = []
        with self._tx(immediate=True) as conn:
            row = conn.execute(
                "SELECT last_metric, crossed_outlier FROM watch_observations WHERE entity_key = ? AND item_id = ?",
                (ekey, item_id),
            ).fetchone()
            if not row:
                events.append("NEW_ITEM")
                if is_outlier_now:
                    events.append("SIGNAL_CROSSED")
                conn.execute(
                    """
                    INSERT INTO watch_observations
                        (entity_key, item_id, published_at, first_seen_at, last_seen_at, last_metric, crossed_outlier)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ekey, item_id, published_at, now, now, metric_val, 1 if is_outlier_now else 0),
                )
            else:
                prev_crossed = int(row["crossed_outlier"])
                if is_outlier_now and prev_crossed == 0:
                    events.append("SIGNAL_CROSSED")
                if metric_val is not None and row["last_metric"] is not None and metric_val > float(row["last_metric"]) * 1.25:
                    events.append("UPDATED_ITEM")
                conn.execute(
                    """
                    UPDATE watch_observations SET
                        last_seen_at = ?, last_metric = COALESCE(?, last_metric),
                        crossed_outlier = MAX(crossed_outlier, ?)
                    WHERE entity_key = ? AND item_id = ?
                    """,
                    (now, metric_val, 1 if is_outlier_now else 0, ekey, item_id),
                )
        return events

    def save_run(self, run_id: str, profile: str, intent_dict: dict[str, Any], envelope_dict: dict[str, Any]) -> None:
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO runs (run_id, created_at, profile, intent_json, envelope_json, gaps_json, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    _utc_now_ts(),
                    profile,
                    json.dumps(intent_dict, ensure_ascii=False),
                    json.dumps(envelope_dict, ensure_ascii=False),
                    json.dumps(envelope_dict.get("gaps") or [], ensure_ascii=False),
                    envelope_dict.get("assessment", {}).get("conclusion_status", "completed"),
                ),
            )

    def load_run(self, run_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        return {
            "run_id": row["run_id"],
            "profile": row["profile"],
            "intent": json.loads(row["intent_json"]),
            "envelope": json.loads(row["envelope_json"]),
            "gaps": json.loads(row["gaps_json"]),
            "status": row["status"],
        }

    def list_health_summary(self) -> list[dict[str, Any]]:
        now = _utc_now_ts()
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM capability_health ORDER BY platform, provider_id").fetchall()
        finally:
            conn.close()
        out = []
        for r in rows:
            d = dict(r)
            d["active_cooldown"] = d["cooldown_until"] > now
            d["remaining_sec"] = max(0, int(d["cooldown_until"] - now))
            out.append(d)
        return out
