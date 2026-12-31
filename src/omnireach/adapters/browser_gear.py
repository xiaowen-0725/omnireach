"""Gear-3 EGO-Browser (`ego-lite` v2.3.1) isolated TaskSpace live DOM fallback adapter.

Follows all ego-browser rules:
- Non-intrusive preflight: does NOT launch a surprise GUI window unless `ego-lite` is already running or `--wake-browser` is passed.
- Uses `createTaskSpace(name)` -> `page.goto(url)` -> `page.evaluate(...)` in Round 1.
- Never attempts to solve or bypass any login wall or CAPTCHA; reports `AUTH_REQUIRED` / `FALSE_200_BLOCK` cleanly.
- Always calls `useTaskSpace(name)` -> `await task.finish({ keep: [] })` in Round 2 to clean up tabs.
"""
from __future__ import annotations

import json
import re
import subprocess
from typing import Any
from urllib.parse import quote


def _extract_leading_metric(raw: Any) -> str | None:
    """Extract numeric token (e.g. '330', '1.2万', '4.5K') from localized aria-labels like '330 喜欢次数。喜欢'."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    m = re.search(r"(\d[\d,]*(?:\.\d+)?\s*(?:[万亿kKmM])?)", s)
    return m.group(1).strip() if m else None

from omnireach.adapters.common import build_evidence_item, extract_json_payload
from omnireach.hygiene import decode_douyin_id_timestamp, inspect_raw_for_false_200, unwrap_aggregator_item
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem, Observation
from omnireach.runtime import AdapterResponse, ExecutionContext


def is_ego_lite_running() -> bool:
    """Fast <10ms process check so default runs never pop up surprise browser windows."""
    try:
        proc = subprocess.run(
            ["pgrep", "-if", "ego-lite|ego lite|Ego.app"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except Exception:
        return False


def _build_target_url_and_extractor(route: CompiledRoute) -> tuple[str, str, str]:
    q_enc = quote(route.compiled_query)
    if route.platform == "x":
        url = f"https://x.com/search?q={q_enc}&src=typed_query&f=top"
        wait_expr = """() => document.querySelectorAll('article[data-testid="tweet"]').length > 0 || /Sign in to X|Log in to X|No results for|没有关于|没有找到|无结果/i.test(document.body?.innerText || "")"""
        js_fn = """
        ({ limit }) => {
          const bodySample = (document.body?.innerText || "").slice(0, 1600);
          const cards = [...document.querySelectorAll('article[data-testid="tweet"]')];
          const items = [];
          for (const el of cards) {
            const timeEl = el.querySelector("time");
            if (!timeEl) continue; // skip promoted Ads lacking timestamp
            const linkEl = timeEl.closest("a") || el.querySelector('a[href*="/status/"]');
            const tweetText = el.querySelector('[data-testid="tweetText"]')?.innerText?.trim() || "";
            const cardText = el.querySelector('[data-testid="card.wrapper"]')?.innerText?.trim() || "";
            const text = tweetText || cardText;
            const userLines = (el.querySelector('[data-testid="User-Name"]')?.innerText || "").split("\\n").map(s => s.trim()).filter(Boolean);
            const authorName = userLines[0] || "";
            const handleLine = userLines.find(s => s.startsWith("@")) || "";
            const likeRaw = el.querySelector('[data-testid="like"], [data-testid="unlike"]')?.getAttribute("aria-label") || el.querySelector('[data-testid="like"]')?.innerText || null;
            const replyRaw = el.querySelector('[data-testid="reply"]')?.getAttribute("aria-label") || el.querySelector('[data-testid="reply"]')?.innerText || null;
            const rtRaw = el.querySelector('[data-testid="retweet"], [data-testid="unretweet"]')?.getAttribute("aria-label") || el.querySelector('[data-testid="retweet"]')?.innerText || null;
            const viewsRaw = el.querySelector('a[href*="/analytics"]')?.getAttribute("aria-label") || el.querySelector('a[href*="/analytics"]')?.innerText || null;
            if (!linkEl?.href && !text) continue;
            items.push({
              title: (text || authorName).slice(0, 140),
              excerpt: text,
              url: linkEl ? linkEl.href : "",
              author: authorName,
              handle: handleLine.replace(/^@/, ""),
              published_at: timeEl.getAttribute("datetime"),
              likes: likeRaw,
              comments: replyRaw,
              shares: rtRaw,
              views: viewsRaw,
            });
            if (items.length >= limit) break;
          }
          return { bodySample, items };
        }
        """
        return url, wait_expr, js_fn

    if route.platform == "xiaohongshu":
        url = f"https://www.xiaohongshu.com/search_result?keyword={q_enc}&source=web_search_result_notes"
        wait_expr = """() => document.querySelectorAll("section.note-item").length > 0 || /登录后查看|扫码登录|没有找到相关/.test(document.body?.innerText || "")"""
        js_fn = """
        ({ limit }) => {
          const bodySample = (document.body?.innerText || "").slice(0, 1600);
          const cards = [...document.querySelectorAll("section.note-item")].slice(0, limit * 2);
          const items = [];
          for (const el of cards) {
            const title = (el.querySelector(".title, a.title span, .footer .title")?.textContent || "").trim();
            const exploreLink = el.querySelector('a[href*="/explore/"]')?.href || "";
            const tokenLink = el.querySelector('a.title[href*="xsec_token"], a[href*="xsec_token"]')?.href || "";
            let finalUrl = exploreLink || tokenLink;
            if (exploreLink && tokenLink) {
              try {
                const tok = new URL(tokenLink).searchParams.get("xsec_token");
                if (tok) finalUrl = `${exploreLink}?xsec_token=${encodeURIComponent(tok)}`;
              } catch (_) {}
            }
            const authorLink = el.querySelector('a.author[href*="/user/profile/"]');
            const authorIdMatch = (authorLink?.href || "").match(/\\/user\\/profile\\/([0-9a-fA-F]+)/);
            const authorName = (el.querySelector(".author .name, .author-wrapper .name, .name")?.textContent || "").trim();
            const timeText = (el.querySelector(".time")?.textContent || "").trim() || null;
            const likes = (el.querySelector(".like-wrapper .count, .count")?.textContent || "").trim() || null;
            if (!title || !finalUrl) continue;
            items.push({
              title,
              excerpt: title,
              url: finalUrl,
              author: authorName,
              author_id: authorIdMatch ? authorIdMatch[1] : null,
              published_at: timeText,
              likes,
            });
            if (items.length >= limit) break;
          }
          return { bodySample, items };
        }
        """
        return url, wait_expr, js_fn

    if route.platform == "douyin":
        url = f"https://www.douyin.com/search/{q_enc}?type=video"
        wait_expr = """() => document.querySelectorAll('a[href*="/video/"]').length > 0 || /扫码登录|验证码|502 Bad Gateway|没有找到/.test(document.body?.innerText || "")"""
        js_fn = """
        ({ limit }) => {
          const bodySample = (document.body?.innerText || "").slice(0, 1600);
          const links = [...document.querySelectorAll('a[href*="/video/"]')];
          const items = [];
          const seen = new Set();
          for (const a of links) {
            const href = a.href || "";
            if (!href || seen.has(href)) continue;
            seen.add(href);
            const card = a.closest("li") || a;
            const lines = (card.innerText || a.innerText || "").split("\\n").map(s => s.trim()).filter(Boolean);
            let likes = null;
            let title = "";
            let author = null;
            for (const ln of lines) {
              if (ln === "合集" || /^\\d{1,2}:\\d{2}(?::\\d{2})?$/.test(ln)) continue;
              if (likes === null && /^\\d+(?:\\.\\d+)?[万wWkK]?$/.test(ln)) {
                likes = ln;
                continue;
              }
              if (ln.startsWith("@")) {
                if (!author) author = ln.slice(1).trim();
                continue;
              }
              if (!title && ln.length >= 4 && !/^\\d+(?:天|周|小时|分钟|个月|年)前$/.test(ln)) {
                title = ln;
              }
            }
            if (!title) continue;
            items.push({
              title: title.slice(0, 140),
              excerpt: title,
              url: href,
              author,
              likes,
            });
            if (items.length >= limit) break;
          }
          return { bodySample, items };
        }
        """
        return url, wait_expr, js_fn

    if route.platform == "tophub":
        url = "https://tophub.today/hot"
        wait_expr = """() => document.querySelectorAll(".medium-txt a[href^='http'], .cc-cd-cb-l a[href^='http']").length > 0"""
        js_fn = """
        ({ limit }) => {
          const bodySample = (document.body?.innerText || "").slice(0, 1600);
          const anchors = [...document.querySelectorAll(".medium-txt a[href^='http'], .cc-cd-cb-l a[href^='http'], .jc-c a[href^='http']")];
          const items = [];
          const seen = new Set();
          for (const a of anchors) {
            const href = a.href || "";
            if (!href || href.includes("tophub.today") || href.includes("tophubdata.com") || href.includes("apps.apple.com") || href.includes("idaily.today") || href.includes("remai.today")) continue;
            const title = (a.textContent || "").trim();
            if (title.length < 4 || seen.has(href)) continue;
            seen.add(href);
            const card = a.closest(".child-item, .cc-cd, tr, li") || a.parentElement;
            const metaText = (card?.querySelector(".small-txt, .cc-cd-lb")?.textContent || "").trim();
            const sourceName = metaText.split(/[·•|\\s]+/)[0] || "今日热榜";
            items.push({ title, excerpt: metaText || sourceName, url: href, author: sourceName });
            if (items.length >= limit) break;
          }
          return { bodySample, items };
        }
        """
        return url, wait_expr, js_fn

    # Default: Sogou WeChat MP search (`wechat_mp`)
    url = f"https://weixin.sogou.com/weixin?type=2&query={q_enc}"
    wait_expr = """() => document.querySelectorAll("ul.news-list > li").length > 0 || /验证码|没有找到|访问过于频繁/.test(document.body?.innerText || "")"""
    js_fn = """
    ({ limit }) => {
      const bodySample = (document.body?.innerText || "").slice(0, 1600);
      const rows = [...document.querySelectorAll("ul.news-list > li")].slice(0, limit);
      const items = rows.map((li) => {
        const a = li.querySelector("h3 a");
        const p = li.querySelector("p.txt-info");
        const acc = li.querySelector(".s-p a.account, .all-time-y2");
        return {
          title: a ? a.textContent.trim() : "",
          excerpt: p ? p.textContent.trim() : "",
          url: a ? a.href : "",
          author: acc ? acc.textContent.trim() : "",
        };
      }).filter((x) => x.title && x.url);
      return { bodySample, items };
    }
    """
    return url, wait_expr, js_fn


def _finish_ego_space(space_name: str) -> None:
    cleanup_js = f"""
const task = await useTaskSpace({json.dumps(space_name)});
await task.finish({{ keep: [] }});
"""
    try:
        subprocess.run(
            ["ego-browser", "nodejs"],
            input=cleanup_js,
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
    except Exception:
        pass


def run_ego_browser(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    if not is_ego_lite_running() and not ctx.intent.wake_browser:
        return AdapterResponse(
            error_status=AttemptStatus.ENV_OFFLINE,
            error_detail="ego-lite is not running (pass --wake-browser or open ego-lite for Gear-3 DOM fallback)",
        )

    limit = min(15, int(route.params.get("limit") or 12))
    target_url, wait_expr, extractor_fn = _build_target_url_and_extractor(route)
    space_name = f"omnireach-{ctx.run_id[-6:]}-{route.platform}"

    round1_js = f"""
const task = await createTaskSpace({json.dumps(space_name)});
const page = task.page("p1");
try {{
  await page.goto({json.dumps(target_url)}, {{ timeout: 10000 }});
}} catch (e) {{
  if (!String(e).includes("Timeout")) throw e;
}}
try {{
  await page.waitForFunction(
    {wait_expr.strip()},
    undefined,
    {{ timeout: 7500 }}
  );
}} catch (_e) {{}}
const currentUrl = await page.url();
const data = await page.evaluate({extractor_fn.strip()}, {{ limit: {limit} }});
data.currentUrl = currentUrl;
console.log("__OMNIREACH_JSON__" + JSON.stringify(data));
"""
    try:
        proc = subprocess.run(
            ["ego-browser", "nodejs"],
            input=round1_js,
            capture_output=True,
            text=True,
            timeout=25.0,
            check=False,
        )
    finally:
        _finish_ego_space(space_name)

    raw = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    if proc.returncode != 0:
        if "failed to start" in raw.lower() or "failed to connect" in raw.lower():
            return AdapterResponse(raw_text=raw, error_status=AttemptStatus.ENV_OFFLINE, error_detail=raw[:200])
        return AdapterResponse(raw_text=raw, error_status=AttemptStatus.PROTOCOL_BROKEN, error_detail=raw[:200])

    marker_idx = raw.find("__OMNIREACH_JSON__")
    json_slice = raw[marker_idx + len("__OMNIREACH_JSON__") :] if marker_idx >= 0 else raw
    payload = extract_json_payload(json_slice)
    if not isinstance(payload, dict):
        return AdapterResponse(raw_text=raw, items=[], explicitly_empty=False)

    body_sample = str(payload.get("bodySample") or "")
    cur_url = str(payload.get("currentUrl") or "")
    raw_rows = payload.get("items") if isinstance(payload.get("items"), list) else []

    if not raw_rows:
        body_low = body_sample.lower()
        if any(err5xx in body_low for err5xx in ("502 bad gateway", "503 service", "504 gateway", "522 connection timed out")):
            return AdapterResponse(raw_text=body_sample, error_status=AttemptStatus.TIMEOUT, error_detail=f"Upstream browser HTTP 5xx: {body_sample[:80]}")
        if any(p in cur_url.lower() for p in ("/login", "i/flow/login", "passport", "signin")):
            return AdapterResponse(raw_text=body_sample, error_status=AttemptStatus.AUTH_REQUIRED, error_detail=f"Redirected to login URL: {cur_url}")
        gate_st, gate_msg = inspect_raw_for_false_200(body_sample)
        if gate_st:
            return AdapterResponse(raw_text=body_sample, error_status=gate_st, error_detail=gate_msg)
        # Also detect generic sign-in walls on X / Xiaohongshu / Douyin when 0 cards mounted
        if any(w in body_sample for w in ("Sign in to X", "Log in to X", "登录后查看", "登录探索更多", "扫码登录", "验证码")):
            return AdapterResponse(raw_text=body_sample, error_status=AttemptStatus.AUTH_REQUIRED, error_detail="Browser session not logged in on target site")
        explicit_zero = any(z in body_sample for z in ("没有找到", "未找到相关", "没有关于", "无结果", "No results for", "换个词试试"))
        if not explicit_zero:
            return AdapterResponse(
                raw_text=body_sample,
                error_status=AttemptStatus.AUTH_REQUIRED if len(body_sample.strip()) < 140 else AttemptStatus.PARSE_DRIFT,
                error_detail="SPA search view yielded 0 cards without explicit empty-state marker (likely unauthenticated)",
            )

    items: list[EvidenceItem] = []
    op = str(route.params.get("operation") or "search_content")
    q_tokens = [t.lower() for t in (route.compiled_query or "").split() if len(t) >= 2]
    for rank_idx, r in enumerate(raw_rows, start=1):
        if not isinstance(r, dict):
            continue
        r_url = str(r.get("url") or "")
        r_title = str(r.get("title") or "")
        if route.platform == "tophub" and op != "hot_rankings" and q_tokens:
            if not any(tok in f"{r_title} {r.get('excerpt', '')}".lower() for tok in q_tokens):
                continue
        pub_ts = r.get("published_at")
        if route.platform == "douyin" and not pub_ts:
            pub_ts = decode_douyin_id_timestamp(r_url, now=ctx.now)
        ev = build_evidence_item(
            platform=route.platform,
            url=r_url,
            title=r_title,
            excerpt=str(r.get("excerpt") or ""),
            author_id=str(r.get("author_id") or "") or None,
            author_name=str(r.get("author") or "") or None,
            author_handle=str(r.get("handle") or "") or None,
            published_at=pub_ts,
            raw_metrics={
                "likes": _extract_leading_metric(r.get("likes")) if route.platform == "x" else r.get("likes"),
                "comments": _extract_leading_metric(r.get("comments")),
                "shares": _extract_leading_metric(r.get("shares")),
                "views": _extract_leading_metric(r.get("views")),
            },
            evidence_grade=EvidenceGrade.RANKING_ENTRY if route.platform == "tophub" else EvidenceGrade.PLATFORM_META,
        )
        if route.platform == "tophub":
            src_name = str(r.get("author") or "今日热榜")
            ev.observations.append(
                Observation(
                    source_provider="ego_browser:tophub",
                    kind="ranking",
                    label=f"{src_name} #{rank_idx}",
                    rank=rank_idx,
                    url=r_url,
                )
            )
            unwrap_aggregator_item("tophub", ev, original_url=r_url, source_name=src_name)
        items.append(ev)
    is_explicit_empty = (len(raw_rows) == 0) or (route.platform == "tophub" and len(raw_rows) > 0 and len(items) == 0)
    return AdapterResponse(raw_text=body_sample or raw, items=items, explicitly_empty=is_explicit_empty)
