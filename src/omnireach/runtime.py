"""M4: Goal-Driven Runtime State Machine, HTTP Gzip+ETag Transport, and 3-Lane Scheduler."""
from __future__ import annotations

import concurrent.futures
import gzip
import ipaddress
import json
import os
import random
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from omnireach.compiler import DialectCompiler
from omnireach.fusion import EvidenceFusionEngine
from omnireach.hygiene import validate_attempt_items
from omnireach.models import (
    AttemptRecord,
    AttemptStatus,
    CompiledRoute,
    EvidenceEnvelope,
    EvidenceItem,
    GapItem,
    PlatformCoverageEntry,
    QueryIR,
)
from omnireach.planner import KnowledgeBase, QueryPlanner
from omnireach.state import StateStore


@dataclass
class AdapterResponse:
    raw_text: str = ""
    items: list[EvidenceItem] = field(default_factory=list)
    explicitly_empty: bool = False
    http_status: int | None = None
    retry_after_sec: int | None = None
    error_status: str | None = None
    error_detail: str | None = None
    discovered_baselines: dict[str, tuple[float, int]] = field(default_factory=dict)


class HttpTransport:
    """Zero-dependency HTTP client with mandatory SSRF/scheme guard, 5MB body cap, gzip/deflate, and ETag 304."""

    MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MB hard cap against memory/gzip bombs

    def __init__(self, state: StateStore):
        self.state = state

    @staticmethod
    def _validate_outbound_url(url: str) -> None:
        parsed = urllib.parse.urlparse(url)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            raise ValueError(f"Blocked disallowed URL scheme: '{scheme}' (only http/https permitted)")
        host = (parsed.hostname or "").strip().lower()
        if not host:
            raise ValueError("Blocked URL with empty hostname")
        # Always block cloud metadata hostnames and link-local ranges
        if host in ("metadata.google.internal", "metadata", "169.254.169.254"):
            raise ValueError(f"Blocked SSRF metadata target: '{host}'")
        # Allow explicitly configured self-hosted DAILYHOT_BASE_URL host even if local
        dailyhot_env = os.environ.get("DAILYHOT_BASE_URL", "").strip()
        allowed_selfhost = urllib.parse.urlparse(dailyhot_env).hostname.lower() if dailyhot_env and urllib.parse.urlparse(dailyhot_env).hostname else None
        if host == allowed_selfhost:
            return
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_link_local or ip.is_loopback or ip.is_private or ip.is_reserved or ip.is_unspecified:
                raise ValueError(f"Blocked SSRF private/link-local IP target: '{host}'")
        except ValueError as exc:
            if "Blocked SSRF" in str(exc):
                raise
            # Hostname (not IP literal): reject obvious localhost aliases
            if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
                raise ValueError(f"Blocked SSRF loopback/local hostname: '{host}'")

    def get(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: float = 15.0,
        use_etag: bool = True,
        status_map: dict[str, str] | None = None,
    ) -> tuple[int, str, dict[str, str], int | None]:
        """Return (http_status, decoded_text, response_headers_lower, retry_after_sec)."""
        self._validate_outbound_url(url)
        req_headers = {
            "User-Agent": "omnireach/0.3.0",
            "Accept": "application/json, text/markdown, text/plain, */*",
            "Accept-Encoding": "gzip, deflate",
        }
        if headers:
            req_headers.update(headers)

        cached = self.state.get_etag_entry(url) if use_etag else None
        if cached:
            # Respect s-maxage freshness window without even hitting network
            age = time.time() - float(cached["cached_at"])
            if age < int(cached.get("s_maxage") or 0):
                body_bytes = Path(cached["cache_file"]).read_bytes()
                return 200, self._decode_bytes(body_bytes), {"x-cache": "hit-smaxage"}, None
            if cached.get("etag"):
                req_headers["If-None-Match"] = str(cached["etag"])
            elif cached.get("last_modified"):
                req_headers["If-Modified-Since"] = str(cached["last_modified"])

        req = urllib.request.Request(url, headers=req_headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = resp.getcode() or 200
                resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
                raw_bytes = self._decompress(resp.read(self.MAX_RESPONSE_BYTES), resp_hdrs.get("content-encoding", ""))
                if use_etag and code == 200:
                    etag = resp_hdrs.get("etag")
                    last_mod = resp_hdrs.get("last-modified")
                    s_max = self._parse_s_maxage(resp_hdrs.get("cache-control", ""))
                    if etag or last_mod or s_max > 0:
                        self.state.save_etag_entry(url, etag, last_mod, s_max, raw_bytes)
                return code, self._decode_bytes(raw_bytes, resp_hdrs.get("content-type", "")), resp_hdrs, None
        except urllib.error.HTTPError as e:
            try:
                resp_hdrs = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
                if e.code == 304 and cached:
                    body_bytes = Path(cached["cache_file"]).read_bytes()
                    return 200, self._decode_bytes(body_bytes), {"x-cache": "304-revalidated"}, None
                err_body = b""
                try:
                    err_body = self._decompress(e.read(), resp_hdrs.get("content-encoding", ""))
                except Exception:
                    pass
                ra = self._parse_retry_after(resp_hdrs.get("retry-after"), e.code, status_map)
                return e.code, err_body.decode("utf-8", errors="replace"), resp_hdrs, ra
            finally:
                e.close()

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout: float = 20.0,
    ) -> tuple[int, str, dict[str, str], int | None]:
        self._validate_outbound_url(url)
        req_headers = {
            "User-Agent": "omnireach/0.3.0",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Accept-Encoding": "gzip, deflate",
        }
        if headers:
            req_headers.update(headers)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = resp.getcode() or 200
                resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
                raw_bytes = self._decompress(resp.read(self.MAX_RESPONSE_BYTES), resp_hdrs.get("content-encoding", ""))
                return code, raw_bytes.decode("utf-8", errors="replace"), resp_hdrs, None
        except urllib.error.HTTPError as e:
            try:
                resp_hdrs = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
                err_body = b""
                try:
                    err_body = self._decompress(e.read(), resp_hdrs.get("content-encoding", ""))
                except Exception:
                    pass
                ra = self._parse_retry_after(resp_hdrs.get("retry-after"), e.code, None)
                return e.code, err_body.decode("utf-8", errors="replace"), resp_hdrs, ra
            finally:
                e.close()

    @staticmethod
    def _decode_bytes(raw: bytes, content_type: str = "") -> str:
        ct = content_type.lower()
        if "charset=" in ct:
            charset = ct.split("charset=", 1)[1].split(";", 1)[0].strip().strip("\"'")
            if charset in ("gbk", "gb2312", "gb18030"):
                try:
                    return raw.decode("gb18030", errors="replace")
                except Exception:
                    pass
            elif charset:
                try:
                    return raw.decode(charset, errors="replace")
                except Exception:
                    pass
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("gb18030", errors="replace")

    @staticmethod
    def _decompress(data: bytes, encoding: str) -> bytes:
        enc = encoding.lower().strip()
        if enc == "gzip" or (len(data) >= 2 and data[:2] == b"\x1f\x8b"):
            try:
                return gzip.decompress(data)
            except Exception:
                return data
        if enc == "deflate":
            try:
                return zlib.decompress(data)
            except Exception:
                try:
                    return zlib.decompress(data, -zlib.MAX_WBITS)
                except Exception:
                    return data
        return data

    @staticmethod
    def _parse_s_maxage(cc: str) -> int:
        for part in cc.split(","):
            p = part.strip().lower()
            if p.startswith("s-maxage="):
                val = p.split("=", 1)[1].strip()
                if val.isdigit():
                    return min(300, int(val))
        return 0

    @staticmethod
    def _parse_retry_after(header_val: str | None, code: int, status_map: dict[str, str] | None) -> int | None:
        if header_val and header_val.strip().isdigit():
            return int(header_val.strip())
        if status_map and str(code) in status_map:
            rule = str(status_map[str(code)])
            if rule.endswith("h") and rule[:-1].isdigit():
                return int(rule[:-1]) * 3600
            if rule.endswith("m") and rule[:-1].isdigit():
                return int(rule[:-1]) * 60
        if code in (566, 567):
            return 3600  # AIHOT 1-hour IP block
        return None


def probe_opencli_bridge(timeout_sec: float = 0.15) -> tuple[bool, str]:
    """10ms non-blocking probe of OpenCLI daemon (`127.0.0.1:19825/status`)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout_sec)
    try:
        if sock.connect_ex(("127.0.0.1", 19825)) != 0:
            return False, "OpenCLI daemon not listening on 127.0.0.1:19825"
    except Exception as exc:
        return False, f"Socket check failed: {exc}"
    finally:
        sock.close()

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            "http://127.0.0.1:19825/status",
            headers={"X-OpenCLI": "1"},
            method="GET",
        )
        with opener.open(req, timeout=0.25) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        ext_ok = bool(
            data.get("extensionConnected")
            or (isinstance(data.get("data"), dict) and data["data"].get("extensionConnected"))
        )
        if ext_ok:
            return True, f"connected (daemon v{data.get('daemonVersion', 'unknown')})"
        return False, "OpenCLI daemon up, but Chrome Browser Bridge extension is disconnected"
    except urllib.error.HTTPError as e:
        e.close()
        return False, f"OpenCLI status HTTP {e.code}"
    except Exception as exc:
        return False, f"OpenCLI status check failed: {exc}"


def wake_chrome_profile(profile_name: str = "Profile 1", max_wait_sec: int = 12) -> bool:
    ok, _ = probe_opencli_bridge()
    if ok:
        return True
    try:
        subprocess.run(
            ["open", "-na", "Google Chrome", "--args", f"--profile-directory={profile_name}", "about:blank"],
            capture_output=True,
            timeout=5,
        )
    except Exception:
        return False
    deadline = time.time() + max_wait_sec
    while time.time() < deadline:
        time.sleep(1.5)
        ok, _ = probe_opencli_bridge()
        if ok:
            return True
    return False


@dataclass
class ExecutionContext:
    run_id: str
    intent: QueryIR
    kb: KnowledgeBase
    state: StateStore
    http: HttpTransport
    opencli_bridge_online: bool = False
    opencli_bridge_msg: str = ""
    browser_jitter_range: tuple[float, float] = (1.5, 3.0)
    now: datetime | None = None


class OmniReachEngine:
    """End-to-end orchestrator wiring M2 Planner -> M3 Compiler -> M4<->M5 Closed-Loop FSM -> M6 Fusion."""

    def __init__(
        self,
        kb: KnowledgeBase | None = None,
        state: StateStore | None = None,
        adapter_registry: dict[str, Callable[[CompiledRoute, ExecutionContext], AdapterResponse]] | None = None,
        browser_jitter_range: tuple[float, float] = (1.5, 3.0),
    ):
        self.kb = kb or KnowledgeBase()
        self.state = state or StateStore()
        self.http = HttpTransport(self.state)
        self.planner = QueryPlanner(self.kb)
        self.compiler = DialectCompiler(self.kb)
        self.fusion = EvidenceFusionEngine()
        self.browser_jitter_range = browser_jitter_range
        if adapter_registry is not None:
            self.adapters = adapter_registry
        else:
            from omnireach.adapters import build_default_adapters

            self.adapters = build_default_adapters()

    def execute_intent(
        self,
        intent: QueryIR,
        query_en_override: str | None = None,
        run_id: str | None = None,
        now: datetime | None = None,
    ) -> EvidenceEnvelope:
        t0 = time.time()
        rid = run_id or f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        intent, plan_meta = self.planner.prepare_intent(intent, query_en_override=query_en_override)
        compiled_routes = self.compiler.compile_plan(intent, now=now)

        # Millisecond preflight check on OpenCLI bridge
        bridge_ok, bridge_msg = (False, "no_browser=True") if intent.no_browser else probe_opencli_bridge()
        if not bridge_ok and intent.wake_browser and not intent.no_browser:
            bridge_ok = wake_chrome_profile()
            bridge_msg = "connected_after_wake" if bridge_ok else "wake_failed"

        ctx = ExecutionContext(
            run_id=rid,
            intent=intent,
            kb=self.kb,
            state=self.state,
            http=self.http,
            opencli_bridge_online=bridge_ok,
            opencli_bridge_msg=bridge_msg,
            browser_jitter_range=self.browser_jitter_range,
            now=now,
        )

        # Group routes by logical track_id (`platform:track:facet:term`)
        tracks_map: dict[str, list[CompiledRoute]] = {}
        for r in compiled_routes:
            tracks_map.setdefault(r.track_id, []).append(r)

        fast_tracks: list[list[CompiledRoute]] = []
        browser_tracks: list[list[CompiledRoute]] = []
        for chain in tracks_map.values():
            # If the primary candidate of this track is a fast Gear-1 route, dispatch in Lane A pool
            if chain[0].lane == "fast":
                fast_tracks.append(chain)
            else:
                browser_tracks.append(chain)

        all_items: list[EvidenceItem] = []
        all_attempts: list[AttemptRecord] = []
        discovered_baselines: dict[str, tuple[float, int]] = {}

        # Lane A: Parallel fast tracks with non-blocking soft deadline (shutdown wait=False avoids Slowloris stall!)
        if fast_tracks:
            soft_deadline = 22.0 if (intent.depth == "thorough" or len(fast_tracks) >= 8) else 15.0
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(10, len(fast_tracks)))
            try:
                fut_map = {pool.submit(self._run_track_chain, chain, ctx): chain for chain in fast_tracks}
                done, not_done = concurrent.futures.wait(fut_map.keys(), timeout=soft_deadline)
                for fut in done:
                    try:
                        t_items, t_attempts, t_base = fut.result()
                        all_items.extend(t_items)
                        all_attempts.extend(t_attempts)
                        discovered_baselines.update(t_base)
                    except Exception as exc:
                        ch = fut_map[fut][0]
                        all_attempts.append(
                            AttemptRecord(
                                route_id=ch.route_id,
                                platform=ch.platform,
                                provider_id=ch.provider_id,
                                endpoint_id=ch.endpoint_id,
                                track_id=ch.track_id,
                                gear=ch.gear,
                                term_used=ch.term_used,
                                compiled_query=ch.compiled_query,
                                status=AttemptStatus.PARSE_DRIFT,
                                error_detail=f"Unhandled worker exception: {exc}",
                            )
                        )
                for fut in not_done:
                    ch = fut_map[fut][0]
                    fut.cancel()
                    all_attempts.append(
                        AttemptRecord(
                            route_id=ch.route_id,
                            platform=ch.platform,
                            provider_id=ch.provider_id,
                            endpoint_id=ch.endpoint_id,
                            track_id=ch.track_id,
                            gear=ch.gear,
                            term_used=ch.term_used,
                            compiled_query=ch.compiled_query,
                            status=AttemptStatus.TIMEOUT,
                            error_detail=f"Exceeded Lane-A soft deadline ({soft_deadline}s)",
                        )
                    )
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        # Lane B: Paced serial browser tracks with phased discovery budget & per-site consecutive-fail stop
        browser_disc_cap = int(plan_meta["browser_budget"]["discovery"])
        browser_calls_used = 0
        last_did_live_browser = False
        site_consec_fails: dict[str, int] = {}

        for chain in browser_tracks:
            plat = chain[0].platform
            if site_consec_fails.get(plat, 0) >= 2:
                all_attempts.append(
                    AttemptRecord(
                        route_id=chain[0].route_id,
                        platform=plat,
                        provider_id=chain[0].provider_id,
                        endpoint_id=chain[0].endpoint_id,
                        track_id=chain[0].track_id,
                        gear=chain[0].gear,
                        term_used=chain[0].term_used,
                        compiled_query=chain[0].compiled_query,
                        status=AttemptStatus.RATE_LIMITED,
                        error_detail="Skipped after 2 consecutive browser failures on platform",
                    )
                )
                continue
            if browser_calls_used >= browser_disc_cap:
                # Try only non-browser fallback gears (Gear 1/4) if present in chain
                non_browser_chain = [r for r in chain if r.gear not in (2, 3)]
                if not non_browser_chain:
                    all_attempts.append(
                        AttemptRecord(
                            route_id=chain[0].route_id,
                            platform=plat,
                            provider_id=chain[0].provider_id,
                            endpoint_id=chain[0].endpoint_id,
                            track_id=chain[0].track_id,
                            gear=chain[0].gear,
                            term_used=chain[0].term_used,
                            compiled_query=chain[0].compiled_query,
                            status=AttemptStatus.QUOTA_HALTED,
                            error_detail=f"Browser discovery phase budget reached ({browser_disc_cap})",
                        )
                    )
                    continue
                chain = non_browser_chain

            if last_did_live_browser and self.browser_jitter_range[1] > 0:
                time.sleep(random.uniform(*self.browser_jitter_range))

            t_items, t_attempts, t_base = self._run_track_chain(chain, ctx)
            did_live_browser = any(
                a.gear in (2, 3)
                and a.elapsed_ms > 0
                and a.status != AttemptStatus.ENV_OFFLINE
                for a in t_attempts
            )
            last_did_live_browser = did_live_browser
            if did_live_browser:
                browser_calls_used += 1
            all_items.extend(t_items)
            all_attempts.extend(t_attempts)
            discovered_baselines.update(t_base)

            if any(a.status in (AttemptStatus.VALID_HIT, AttemptStatus.VALID_EMPTY) for a in t_attempts):
                site_consec_fails[plat] = 0
            elif any(
                a.gear in (2, 3)
                and a.status
                not in (
                    AttemptStatus.ENV_OFFLINE,
                    AttemptStatus.FILTER_MISMATCH,
                    AttemptStatus.QUOTA_HALTED,
                )
                for a in t_attempts
            ):
                site_consec_fails[plat] = site_consec_fails.get(plat, 0) + 1

        # Pull cached baselines from state.sqlite for all seen actors
        round2_terms: list[str] = []
        if intent.expand_round2 and intent.operation == "search_content":
            from omnireach.trends import discover_round2_terms

            already_used = {r.term_used.lower() for r in compiled_routes if r.term_used}
            round2_terms = discover_round2_terms(
                seed_query=intent.raw_query,
                round1_items=all_items,
                http=self.http,
                exclude_terms=already_used,
                max_terms=2,
            )
            if round2_terms:
                from omnireach.models import EvidenceRole, QueryFacet

                r2_intent = QueryIR(
                    raw_query=intent.raw_query,
                    objective=intent.objective,
                    profile=intent.profile,
                    operation=intent.operation,
                    facets=[
                        QueryFacet(
                            id="round2_expanded_demand",
                            role=EvidenceRole.DEMAND,
                            terms_zh=round2_terms,
                            terms_en=round2_terms,
                        )
                    ],
                    constraints=intent.constraints,
                    platforms=list(intent.platforms),
                    required_platforms=list(intent.required_platforms),
                    depth="standard",
                    commercial=intent.commercial,
                    allow_paid=intent.allow_paid,
                    max_cost_usd=intent.max_cost_usd,
                    max_cost_cny=intent.max_cost_cny,
                    no_browser=intent.no_browser,
                    wake_browser=False,
                    expand_round2=False,
                    token_budget=intent.token_budget,
                )
                r2_routes = self.compiler.compile_plan(r2_intent, now=now)
                r2_tracks: dict[str, list[CompiledRoute]] = {}
                for rr in r2_routes:
                    if rr.lane == "fast":
                        r2_tracks.setdefault(rr.track_id, []).append(rr)
                if r2_tracks:
                    pool2 = concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(r2_tracks)))
                    try:
                        fmap = {pool2.submit(self._run_track_chain, ch, ctx): ch for ch in r2_tracks.values()}
                        done2, not_done2 = concurrent.futures.wait(fmap.keys(), timeout=12.0)
                        for fut in done2:
                            try:
                                it2, att2, b2 = fut.result()
                                all_items.extend(it2)
                                all_attempts.extend(att2)
                                discovered_baselines.update(b2)
                            except Exception:
                                pass
                        for fut in not_done2:
                            fut.cancel()
                    finally:
                        pool2.shutdown(wait=False, cancel_futures=True)

        # Optional on-demand Stage-2 Author Follower & Baseline Enrichment (Xiaohongshu / Douyin via EGO-Browser)
        author_enrichment_summary: dict[str, Any] | None = None
        if intent.enrich_authors:
            from omnireach.adapters.browser_gear import enrich_authors_via_ego

            author_enrichment_summary = enrich_authors_via_ego(
                items=all_items,
                ctx=ctx,
                discovered_baselines=discovered_baselines,
                max_authors=intent.enrich_authors_limit,
            )

        for it in all_items:
            actor_raw = it.author.get("handle") or it.author.get("id") or it.author.get("name")
            aid = it.actor_id or (f"{it.platform}:{str(actor_raw).strip().lower()}" if actor_raw else "")
            if aid and aid not in discovered_baselines:
                actor_short = aid.split(":", 1)[1] if ":" in aid else aid
                cached_b = self.state.get_entity_baseline(it.platform, actor_short)
                if cached_b:
                    discovered_baselines[aid] = cached_b

        # Build Coverage Ledger & Gaps across ALL requested/required platforms
        coverage_ledger, gaps = self._build_coverage_and_gaps(intent, all_items, all_attempts)

        # M6: 4-Layer Fusion, Provenance Dedup, Platform Calibration, and Multi-Dimensional Assessment
        fused_items, assessment, hygiene_stats = self.fusion.fuse_and_assess(
            items=all_items,
            coverage_ledger=coverage_ledger,
            intent=intent,
            min_required_coverage_ratio=float(plan_meta["min_required_coverage_ratio"]),
            entity_baselines=discovered_baselines,
            now=now,
        )

        elapsed_ms = int((time.time() - t0) * 1000)
        envelope = EvidenceEnvelope(
            schema_version="3.0",
            run_id=rid,
            request={
                "raw_query": intent.raw_query,
                "objective": intent.objective,
                "profile": intent.profile,
                "depth": intent.depth,
                "platforms": intent.platforms,
                "required_platforms": intent.required_platforms,
                "published_within": intent.constraints.published_within,
                "allow_paid": intent.allow_paid,
                "commercial": intent.commercial,
                "elapsed_ms": elapsed_ms,
                "opencli_bridge": "online" if bridge_ok else f"offline ({bridge_msg})",
                "lexicon_matched_concepts": plan_meta["lexicon_matched_concepts"],
                "semantic_expansion_complete": plan_meta["semantic_expansion_complete"],
                "round2_expansion_terms": round2_terms,
                "author_enrichment": author_enrichment_summary,
            },
            coverage_ledger=coverage_ledger,
            assessment=assessment,
            items=fused_items,
            gaps=gaps,
            attempts=all_attempts,
            dormant_slots=self.compiler.list_dormant_slots(),
            hygiene_stats=hygiene_stats,
        )
        self.state.save_run(rid, intent.profile, asdict(intent), envelope.to_dict())
        return envelope

    def resume_run(
        self,
        run_id: str,
        allow_paid: bool = False,
        max_cost_usd: float = 0.0,
        max_cost_cny: float = 0.0,
        wake_browser: bool = False,
        now: datetime | None = None,
    ) -> EvidenceEnvelope | None:
        """Resume an interrupted or partial run without re-executing platforms that already succeeded."""
        from omnireach.models import CommentSample, Observation

        saved = self.state.load_run(run_id)
        if not saved:
            return None
        orig_env = saved["envelope"]
        orig_ledger_raw = orig_env.get("coverage_ledger") or {}
        pending_plats = [
            p
            for p, entry in orig_ledger_raw.items()
            if entry.get("status") not in ("online_hit", "online_zero", "degraded_hit")
        ]
        if not pending_plats:
            # Everything already completed; reconstruct envelope cleanly
            return self._rehydrate_envelope(orig_env)

        resume_intent = QueryIR.from_dict(saved["intent"])
        resume_intent.platforms = pending_plats
        resume_intent.expand_round2 = False
        resume_intent.allow_paid = bool(allow_paid)
        resume_intent.max_cost_usd = float(max_cost_usd) if allow_paid else 0.0
        resume_intent.max_cost_cny = float(max_cost_cny) if allow_paid else 0.0
        resume_intent.wake_browser = bool(wake_browser)

        sup_env = self.execute_intent(resume_intent, now=now)

        merged_ledger: dict[str, PlatformCoverageEntry] = {
            pk: PlatformCoverageEntry(**pv) for pk, pv in orig_ledger_raw.items()
        }
        for pk, pv in sup_env.coverage_ledger.items():
            if pv.status in ("online_hit", "online_zero", "degraded_hit") or pk not in merged_ledger:
                merged_ledger[pk] = pv

        combined_items: list[EvidenceItem] = []
        for raw_it in orig_env.get("items") or []:
            it_copy = dict(raw_it)
            it_copy.pop("calibrated_signal", None)
            it_copy["observations"] = [Observation(**o) for o in (it_copy.get("observations") or []) if isinstance(o, dict)]
            it_copy["top_comments"] = [CommentSample(**c) for c in (it_copy.get("top_comments") or []) if isinstance(c, dict)]
            combined_items.append(EvidenceItem(**it_copy))
        combined_items.extend(sup_env.items)

        full_intent = QueryIR.from_dict(saved["intent"])
        profile_cfg = self.kb.profiles.get(full_intent.profile) or {}
        min_ratio = float(profile_cfg.get("min_required_coverage_ratio", 0.8))
        fused, assess, hstats = self.fusion.fuse_and_assess(
            combined_items, merged_ledger, full_intent, min_required_coverage_ratio=min_ratio, now=now
        )
        remaining_gaps = [
            g
            for g in sup_env.gaps
            if merged_ledger.get(g.platform)
            and merged_ledger[g.platform].status not in ("online_hit", "online_zero", "degraded_hit")
        ]
        req_meta = dict(sup_env.request)
        req_meta["resumed_from"] = run_id
        req_meta["resumed_platforms"] = pending_plats
        final_env = EvidenceEnvelope(
            schema_version="3.0",
            run_id=sup_env.run_id,
            request=req_meta,
            coverage_ledger=merged_ledger,
            assessment=assess,
            items=fused,
            gaps=remaining_gaps,
            attempts=sup_env.attempts,
            dormant_slots=sup_env.dormant_slots,
            hygiene_stats=hstats,
        )
        self.state.save_run(final_env.run_id, full_intent.profile, saved["intent"], final_env.to_dict())
        return final_env

    @staticmethod
    def _rehydrate_envelope(raw: dict[str, Any]) -> EvidenceEnvelope:
        from omnireach.models import AssessmentVector, CalibratedSignal, CommentSample, Observation

        ledger = {k: PlatformCoverageEntry(**v) for k, v in (raw.get("coverage_ledger") or {}).items()}
        items: list[EvidenceItem] = []
        for it in raw.get("items") or []:
            c = dict(it)
            cs = c.pop("calibrated_signal", None)
            c["observations"] = [Observation(**o) for o in (c.get("observations") or []) if isinstance(o, dict)]
            c["top_comments"] = [CommentSample(**cm) for cm in (c.get("top_comments") or []) if isinstance(cm, dict)]
            obj = EvidenceItem(**c)
            if isinstance(cs, dict):
                obj.calibrated_signal = CalibratedSignal(**cs)
            items.append(obj)
        return EvidenceEnvelope(
            schema_version=str(raw.get("schema_version") or "3.0"),
            run_id=str(raw.get("run_id") or ""),
            request=dict(raw.get("request") or {}),
            coverage_ledger=ledger,
            assessment=AssessmentVector(**(raw.get("assessment") or {})),
            items=items,
            gaps=[GapItem(**g) for g in (raw.get("gaps") or []) if isinstance(g, dict)],
            attempts=[AttemptRecord(**a) for a in (raw.get("attempts") or []) if isinstance(a, dict)],
            dormant_slots=list(raw.get("dormant_slots") or []),
            hygiene_stats=dict(raw.get("hygiene_stats") or {}),
        )

    def _run_track_chain(
        self, chain: list[CompiledRoute], ctx: ExecutionContext
    ) -> tuple[list[EvidenceItem], list[AttemptRecord], dict[str, tuple[float, int]]]:
        """M4 <-> M5 per-attempt closed-loop state machine within a single mirror/escalation chain."""
        attempts: list[AttemptRecord] = []
        baselines: dict[str, tuple[float, int]] = {}

        for idx, route in enumerate(chain):
            prov_cfg = self.kb.providers.get(route.provider_id) or {}
            t_start = time.time()

            # Gate 0: Commercial license scope enforcement (e.g. AIHOT non-commercial clause)
            if ctx.intent.commercial and prov_cfg.get("license_scope") == "non_commercial_only":
                attempts.append(
                    AttemptRecord(
                        route_id=route.route_id,
                        platform=route.platform,
                        provider_id=route.provider_id,
                        endpoint_id=route.endpoint_id,
                        track_id=route.track_id,
                        gear=route.gear,
                        term_used=route.term_used,
                        compiled_query=route.compiled_query,
                        status=AttemptStatus.LICENSE_SKIPPED,
                        error_detail=f"Skipped provider '{route.provider_id}' (license_scope=non_commercial_only under --commercial)",
                        constraint_report=route.constraint_report,
                    )
                )
                continue

            # Gate 1: Capability-scoped cooldown check
            in_cd, cd_reason = self.state.is_in_cooldown(
                route.provider_id, route.endpoint_id, ctx.intent.operation, route.platform
            )
            if in_cd:
                attempts.append(
                    AttemptRecord(
                        route_id=route.route_id,
                        platform=route.platform,
                        provider_id=route.provider_id,
                        endpoint_id=route.endpoint_id,
                        track_id=route.track_id,
                        gear=route.gear,
                        term_used=route.term_used,
                        compiled_query=route.compiled_query,
                        status=AttemptStatus.RATE_LIMITED,
                        error_detail=f"Cooldown skip: {cd_reason}",
                        constraint_report=route.constraint_report,
                    )
                )
                continue

            # Gate 2: Provider-wide shared rate-limit group (e.g. AIHOT 150 req/h)
            rl_group = prov_cfg.get("rate_limit_group")
            if isinstance(rl_group, dict) and rl_group.get("id"):
                ok_rl, wait_s = self.state.check_and_record_rate_group(
                    str(rl_group["id"]),
                    max_per_minute=rl_group.get("max_per_minute"),
                    max_per_hour=rl_group.get("max_per_hour"),
                )
                if not ok_rl:
                    attempts.append(
                        AttemptRecord(
                            route_id=route.route_id,
                            platform=route.platform,
                            provider_id=route.provider_id,
                            endpoint_id=route.endpoint_id,
                            track_id=route.track_id,
                            gear=route.gear,
                            term_used=route.term_used,
                            compiled_query=route.compiled_query,
                            status=AttemptStatus.RATE_LIMITED,
                            error_detail=f"Shared rate-limit group '{rl_group['id']}' reached; retry in {wait_s}s",
                            constraint_report=route.constraint_report,
                        )
                    )
                    continue

            # Gate 3: OpenCLI fast 10ms offline skip for Gear-2 browser bridge routes
            if route.gear == 2 and prov_cfg.get("requires_opencli_bridge", False) and not ctx.opencli_bridge_online:
                attempts.append(
                    AttemptRecord(
                        route_id=route.route_id,
                        platform=route.platform,
                        provider_id=route.provider_id,
                        endpoint_id=route.endpoint_id,
                        track_id=route.track_id,
                        gear=route.gear,
                        term_used=route.term_used,
                        compiled_query=route.compiled_query,
                        status=AttemptStatus.ENV_OFFLINE,
                        error_detail=ctx.opencli_bridge_msg,
                        constraint_report=route.constraint_report,
                    )
                )
                continue

            # Gate 4: Atomic Tier-2 Freemium / Tier-3 Paid Budget Reservation
            reservation_id: str | None = None
            if route.tier in (2, 3):
                allowed, res_or_err, idem_key = self.state.reserve_quota(
                    run_id=ctx.run_id,
                    provider_id=route.provider_id,
                    tier=route.tier,
                    quota_policy=prov_cfg.get("quota_policy") or {},
                    cost_model=prov_cfg.get("cost_model") or {},
                    logical_op_fingerprint=f"{route.platform}:{route.endpoint_id}:{route.compiled_query}",
                    allow_paid=ctx.intent.allow_paid,
                    max_run_cost_usd=ctx.intent.max_cost_usd,
                    max_run_cost_cny=ctx.intent.max_cost_cny,
                    duration_sec=route.params.get("duration_sec"),
                )
                if not allowed:
                    attempts.append(
                        AttemptRecord(
                            route_id=route.route_id,
                            platform=route.platform,
                            provider_id=route.provider_id,
                            endpoint_id=route.endpoint_id,
                            track_id=route.track_id,
                            gear=route.gear,
                            term_used=route.term_used,
                            compiled_query=route.compiled_query,
                            status=AttemptStatus.QUOTA_HALTED,
                            error_detail=res_or_err,
                            constraint_report=route.constraint_report,
                        )
                    )
                    continue
                reservation_id = res_or_err
                route.params["idempotency_key"] = idem_key

            # Execute single attempt via registered adapter
            adapter_fn = self.adapters.get(route.provider_id) or self.adapters.get("__declarative__")
            if adapter_fn is None:
                if reservation_id:
                    self.state.settle_reservation(reservation_id, succeeded=False)
                continue

            try:
                resp = adapter_fn(route, ctx)
            except subprocess.TimeoutExpired:
                resp = AdapterResponse(error_status=AttemptStatus.TIMEOUT, error_detail="Subprocess timed out")
            except Exception as exc:
                resp = AdapterResponse(error_status=AttemptStatus.PARSE_DRIFT, error_detail=f"Adapter error: {exc}")

            elapsed_ms = int((time.time() - t_start) * 1000)
            baselines.update(resp.discovered_baselines)
            for actor_k, (med_v, samp_n) in resp.discovered_baselines.items():
                short_actor = actor_k.split(":", 1)[1] if ":" in actor_k else actor_k
                self.state.save_entity_baseline(route.platform, short_actor, "likes", med_v, samp_n)

            if resp.error_status:
                if reservation_id:
                    self.state.settle_reservation(reservation_id, succeeded=False)
                self.state.record_outcome(
                    route.provider_id,
                    route.endpoint_id,
                    ctx.intent.operation,
                    route.platform,
                    resp.error_status,
                    error_detail=resp.error_detail,
                    retry_after_sec=resp.retry_after_sec,
                )
                attempts.append(
                    AttemptRecord(
                        route_id=route.route_id,
                        platform=route.platform,
                        provider_id=route.provider_id,
                        endpoint_id=route.endpoint_id,
                        track_id=route.track_id,
                        gear=route.gear,
                        term_used=route.term_used,
                        compiled_query=route.compiled_query,
                        status=resp.error_status,
                        elapsed_ms=elapsed_ms,
                        error_detail=resp.error_detail,
                        constraint_report=route.constraint_report,
                    )
                )
                # Escalate immediately to next Gear/Provider in chain!
                continue

            # M5 Semantic Validation Feedback Gate
            v_status, valid_items, v_err = validate_attempt_items(
                raw_text=resp.raw_text,
                items=resp.items,
                explicitly_empty=resp.explicitly_empty,
                window=ctx.intent.constraints.published_within,
                strict_time_filter=True,
                now=ctx.now,
            )

            if v_status == AttemptStatus.PARSE_DRIFT and resp.raw_text:
                drift_file = self.state.cache_dir / "drift" / f"{route.provider_id}_{int(time.time())}.txt"
                drift_file.write_text(resp.raw_text[:2000], encoding="utf-8")

            succeeded = v_status in (AttemptStatus.VALID_HIT, AttemptStatus.VALID_EMPTY, AttemptStatus.PARTIAL)
            if reservation_id:
                self.state.settle_reservation(reservation_id, succeeded=succeeded)

            self.state.record_outcome(
                route.provider_id,
                route.endpoint_id,
                ctx.intent.operation,
                route.platform,
                v_status,
                error_detail=v_err,
                retry_after_sec=resp.retry_after_sec,
            )

            attempts.append(
                AttemptRecord(
                    route_id=route.route_id,
                    platform=route.platform,
                    provider_id=route.provider_id,
                    endpoint_id=route.endpoint_id,
                    track_id=route.track_id,
                    gear=route.gear,
                    term_used=route.term_used,
                    compiled_query=route.compiled_query,
                    status=v_status,
                    raw_count=len(resp.items),
                    valid_count=len(valid_items),
                    elapsed_ms=elapsed_ms,
                    error_detail=v_err,
                    constraint_report=route.constraint_report,
                )
            )

            if succeeded:
                # Stamp provenance, facet role, and 1-based rank for Max-Variant RRF
                index_key = f"{route.platform}:{route.track_kind}:{route.facet_id}"
                for rank_idx, item in enumerate(valid_items, start=1):
                    if route.provider_id not in item.discovered_by_providers:
                        item.discovered_by_providers.append(route.provider_id)
                    if index_key not in item.discovered_by_indexes:
                        item.discovered_by_indexes.append(index_key)
                    if route.track_id not in item.matched_tracks:
                        item.matched_tracks.append(route.track_id)
                    if route.facet_id not in item.matched_facets:
                        item.matched_facets.append(route.facet_id)
                    if index_key not in item.matched_variants or rank_idx < item.matched_variants[index_key]:
                        item.matched_variants[index_key] = rank_idx
                    if item.evidence_role == "discovery" and route.evidence_role != "discovery":
                        item.evidence_role = route.evidence_role
                # In-track success! Stop firing redundant mirrors in the same track chain.
                return valid_items, attempts, baselines

        return [], attempts, baselines

    def _build_coverage_and_gaps(
        self,
        intent: QueryIR,
        all_items: list[EvidenceItem],
        all_attempts: list[AttemptRecord],
    ) -> tuple[dict[str, PlatformCoverageEntry], list[GapItem]]:
        ledger: dict[str, PlatformCoverageEntry] = {}
        gaps: list[GapItem] = []

        target_set = list(dict.fromkeys(list(intent.platforms) + list(intent.required_platforms)))
        for plat in target_set:
            req = plat in intent.required_platforms
            plat_cfg = self.kb.platforms.get(plat) or {}
            is_agg = bool(plat_cfg.get("is_aggregator", False))
            p_attempts = [a for a in all_attempts if a.platform == plat]
            if is_agg:
                p_items = [
                    it for it in all_items if it.platform == plat or plat in it.discovered_by_providers
                ]
            else:
                p_items = [it for it in all_items if it.platform == plat]
            tried = list(dict.fromkeys(a.provider_id for a in p_attempts))
            succeeded = list(
                dict.fromkeys(
                    a.provider_id
                    for a in p_attempts
                    if a.status in (AttemptStatus.VALID_HIT, AttemptStatus.VALID_EMPTY, AttemptStatus.PARTIAL)
                )
            )
            creport: dict[str, str] = {}
            for a in p_attempts:
                creport.update(a.constraint_report)

            if not p_attempts:
                status = "dormant_unconfigured"
                hint = self._suggest_unlock_hint(plat)
                gaps.append(
                    GapItem(
                        gap_id=f"gap_{plat}_unconfigured",
                        platform=plat,
                        capability=intent.operation,
                        facet_id="all",
                        reason="No ready local or configured key provider for platform",
                        suggested_providers=self._suggest_providers_for_platform(plat),
                    )
                )
            elif succeeded:
                had_prior_fail = any(
                    a.status not in (AttemptStatus.VALID_HIT, AttemptStatus.VALID_EMPTY, AttemptStatus.PARTIAL)
                    for a in p_attempts
                )
                had_auth_or_block = any(
                    a.status in (AttemptStatus.AUTH_REQUIRED, AttemptStatus.FALSE_200_BLOCK)
                    for a in p_attempts
                )
                if len(p_items) > 0:
                    status = "degraded_hit" if had_prior_fail else "online_hit"
                    hint = None
                elif had_auth_or_block:
                    status = "blindspot_skipped"
                    reasons = list(dict.fromkeys(f"{a.provider_id}:{a.status}" for a in p_attempts))
                    hint = self._action_hint_from_attempts(p_attempts, plat)
                    gaps.append(
                        GapItem(
                            gap_id=f"gap_{plat}_auth_blocked",
                            platform=plat,
                            capability=intent.operation,
                            facet_id="all",
                            reason="; ".join(reasons),
                            suggested_providers=self._suggest_providers_for_platform(plat),
                        )
                    )
                else:
                    status = "online_zero"
                    hint = None
            else:
                status = "blindspot_skipped"
                reasons = list(dict.fromkeys(f"{a.provider_id}:{a.status}" for a in p_attempts))
                hint = self._action_hint_from_attempts(p_attempts, plat)
                gaps.append(
                    GapItem(
                        gap_id=f"gap_{plat}_failed",
                        platform=plat,
                        capability=intent.operation,
                        facet_id="all",
                        reason="; ".join(reasons),
                        suggested_providers=self._suggest_providers_for_platform(plat),
                    )
                )

            ledger[plat] = PlatformCoverageEntry(
                platform=plat,
                required=req,
                status=status,
                valid_items=len(p_items),
                providers_tried=tried,
                providers_succeeded=succeeded,
                constraint_report=creport,
                action_hint=hint,
            )
        return ledger, gaps

    def _suggest_providers_for_platform(self, platform: str) -> list[str]:
        out: list[str] = []
        for pid, pcfg in self.kb.providers.items():
            if platform in (pcfg.get("platforms") or []):
                out.append(pid)
        return sorted(out)

    def _suggest_unlock_hint(self, platform: str) -> str:
        cands = self._suggest_providers_for_platform(platform)
        for pid in cands:
            pcfg = self.kb.providers.get(pid) or {}
            envs = pcfg.get("requires_env") or []
            if envs:
                return f"Configure {envs[0]} ({pid}) or enable browser session"
        return "Configure a provider or enable browser bridge"

    def _action_hint_from_attempts(self, attempts: list[AttemptRecord], platform: str) -> str:
        statuses = {a.status for a in attempts}
        if AttemptStatus.ENV_OFFLINE in statuses:
            return f"Open Chrome with OpenCLI Bridge or use EGO-Browser (or set paid fallback key for {platform})"
        if AttemptStatus.AUTH_REQUIRED in statuses:
            return f"Sign in to {platform} in EGO-Browser or Chrome"
        if AttemptStatus.QUOTA_HALTED in statuses:
            return f"Run `omnireach fill-gaps <run_id> --allow-paid --max-cost-usd 0.10` to fill {platform}"
        return f"Check `omnireach status` cooldowns for {platform}"
