"""GitHub adapters: `gh search repos` (TIME_SLICE & KEYWORD_SEARCH) + `opencli github-trending`."""
from __future__ import annotations

import re

from omnireach.adapters.common import build_evidence_item, run_cli_json, sanitize_cli_query
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem, Observation
from omnireach.runtime import AdapterResponse, ExecutionContext


def _concise_gh_keyword(raw_term: str) -> str:
    cleaned = sanitize_cli_query(re.sub(r'["\']', "", raw_term))
    cleaned = re.sub(r"\b(?:OR|AND)\b", " ", cleaned).strip()
    if not cleaned:
        return ""
    stop = {"workflow", "architecture", "generator", "automation"}
    toks = [t for t in cleaned.split() if t.lower() not in stop]
    return sanitize_cli_query(" ".join((toks or cleaned.split())[:3]))


def run_gh_cli(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = min(30, int(route.params.get("limit") or 15))
    operation = route.params.get("operation") or "search_content"
    cmd = ["gh", "search", "repos"]

    kw = ""
    if operation != "hot_rankings":
        kw = _concise_gh_keyword(str(route.params.get("filter_keyword") or route.compiled_query or ""))
    if kw:
        cmd.append(kw)

    if route.params.get("created"):
        cmd.extend(["--created", str(route.params["created"])])
    elif route.params.get("updated"):
        cmd.extend(["--updated", str(route.params["updated"])])

    if route.params.get("stars"):
        cmd.extend(["--stars", str(route.params["stars"])])
    elif operation == "hot_rankings":
        cmd.extend(["--stars", ">=15"])

    cmd.extend(
        [
            "--sort",
            str(route.params.get("sort") or "stars"),
            "--limit",
            str(limit),
            "--json",
            "fullName,stargazersCount,forksCount,description,createdAt,updatedAt,url,owner",
        ]
    )

    code, raw, parsed = run_cli_json(cmd, timeout=18.0)
    if code != 0:
        low = raw.lower()
        if "rate limit" in low or "403" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.RATE_LIMITED, error_detail=raw[:240])
        if "auth" in low or "login" in low:
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.AUTH_REQUIRED, error_detail=raw[:240])
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:240])

    if not isinstance(parsed, list):
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=False)

    items: list[EvidenceItem] = []
    for repo in parsed:
        if not isinstance(repo, dict):
            continue
        full_name = str(repo.get("fullName") or "")
        url = str(repo.get("url") or (f"https://github.com/{full_name}" if full_name else ""))
        if not full_name or not url:
            continue
        owner_obj = repo.get("owner") if isinstance(repo.get("owner"), dict) else {}
        owner_login = str(owner_obj.get("login") or (full_name.split("/")[0] if "/" in full_name else ""))
        pub_ts = repo.get("createdAt") if route.params.get("created") else (repo.get("updatedAt") or repo.get("createdAt"))
        items.append(
            build_evidence_item(
                platform="github",
                url=url,
                title=full_name,
                excerpt=str(repo.get("description") or ""),
                native_id=full_name.lower(),
                author_handle=owner_login or None,
                author_name=owner_login or None,
                published_at=pub_ts,
                language="en",
                raw_metrics={
                    "stars": repo.get("stargazersCount"),
                    "forks": repo.get("forksCount"),
                },
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(parsed) == 0))


def run_opencli_public_github(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    limit = int(route.params.get("limit") or 15)
    operation = route.params.get("operation") or "search_content"
    code, raw, parsed = run_cli_json(["opencli", "github-trending", "repos", "-f", "json"], timeout=15.0)
    if code != 0 or not isinstance(parsed, dict):
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:200])

    rows = parsed.get("data") if isinstance(parsed.get("data"), list) else []
    q_tokens = [t.lower() for t in (route.compiled_query or "").split() if len(t) >= 2]
    items: list[EvidenceItem] = []
    for idx, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            continue
        name = str(r.get("repo") or r.get("fullName") or r.get("name") or r.get("title") or "").strip().lstrip("/")
        desc = str(r.get("description") or r.get("desc") or "")
        url = str(r.get("url") or (f"https://github.com/{name}" if name else ""))
        if not name or not url:
            continue
        if operation != "hot_rankings" and q_tokens:
            hay = f"{name} {desc}".lower()
            if not any(tok in hay for tok in q_tokens):
                continue
        owner = name.split("/")[0] if "/" in name else None
        ev = build_evidence_item(
            platform="github",
            url=url,
            title=name,
            excerpt=desc,
            native_id=name.lower(),
            author_handle=owner,
            author_name=owner,
            language="en",
            raw_metrics={"stars": r.get("stars") or r.get("totalStars"), "forks": r.get("forks")},
            evidence_grade=EvidenceGrade.RANKING_ENTRY,
        )
        ev.observations.append(
            Observation(
                source_provider="opencli_public:github_trending",
                kind="ranking",
                label=f"GitHub Trending #{idx}",
                rank=idx,
                url=url,
            )
        )
        items.append(ev)
        if len(items) >= limit:
            break

    return AdapterResponse(raw_text=raw, items=items, explicitly_empty=(len(rows) == 0 or len(items) == 0))
