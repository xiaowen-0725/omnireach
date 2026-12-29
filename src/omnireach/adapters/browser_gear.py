"""Gear-3 EGO-Browser (`ego-lite` v2.3.1) isolated TaskSpace live DOM fallback adapter.

Follows all ego-browser rules:
- Non-intrusive preflight: does NOT launch a surprise GUI window unless `ego-lite` is already running or `--wake-browser` is passed.
- Uses `createTaskSpace(name)` -> `page.goto(url)` -> `page.evaluate(...)` in Round 1.
- Never attempts to solve or bypass any login wall or CAPTCHA; reports `AUTH_REQUIRED` / `FALSE_200_BLOCK` cleanly.
- Always calls `useTaskSpace(name)` -> `await task.finish({ keep: [] })` in Round 2 to clean up tabs.
"""
from __future__ import annotations

import json
import subprocess
from urllib.parse import quote

from omnireach.adapters.common import build_evidence_item, extract_json_payload
from omnireach.hygiene import inspect_raw_for_false_200
from omnireach.models import AttemptStatus, CompiledRoute, EvidenceGrade, EvidenceItem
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


def _build_target_url_and_extractor(route: CompiledRoute) -> tuple[str, str]:
    q_enc = quote(route.compiled_query)
    if route.platform == "x":
        url = f"https://x.com/search?q={q_enc}&src=typed_query&f=top"
        js_fn = """
        ({ limit }) => {
          const bodySample = (document.body?.innerText || "").slice(0, 1600);
          const cards = [...document.querySelectorAll('article[data-testid="tweet"]')].slice(0, limit);
          const items = cards.map((el) => {
            const text = el.querySelector('[data-testid="tweetText"]')?.innerText?.trim() || "";
            const timeEl = el.querySelector("time");
            const linkEl = timeEl?.closest("a") || el.querySelector('a[href*="/status/"]');
            const authorEl = el.querySelector('[data-testid="User-Name"]');
            return {
              title: text.slice(0, 140),
              excerpt: text,
              url: linkEl ? linkEl.href : "",
              author: authorEl ? authorEl.innerText.split("\\n")[0] : "",
              published_at: timeEl ? timeEl.getAttribute("datetime") : null,
            };
          }).filter((x) => x.url || x.title);
          return { bodySample, items };
        }
        """
        return url, js_fn

    if route.platform == "xiaohongshu":
        url = f"https://www.xiaohongshu.com/search_result?keyword={q_enc}&source=web_search_result_notes"
        js_fn = """
        ({ limit }) => {
          const bodySample = (document.body?.innerText || "").slice(0, 1600);
          const cards = [...document.querySelectorAll("section.note-item")].slice(0, limit);
          const items = cards.map((el) => {
            const title = el.querySelector(".title, a.title")?.textContent?.trim() || "";
            const linkEl = el.querySelector('a[href*="/explore/"], a[href*="/search_result/"]') || el.querySelector("a");
            const author = el.querySelector(".author .name, .name")?.textContent?.trim() || "";
            const likes = el.querySelector(".like-wrapper .count, .count")?.textContent?.trim() || null;
            return {
              title,
              excerpt: title,
              url: linkEl ? linkEl.href : "",
              author,
              likes,
            };
          }).filter((x) => x.title && x.url);
          return { bodySample, items };
        }
        """
        return url, js_fn

    if route.platform == "douyin":
        url = f"https://www.douyin.com/search/{q_enc}?type=video"
        js_fn = """
        ({ limit }) => {
          const bodySample = (document.body?.innerText || "").slice(0, 1600);
          const links = [...document.querySelectorAll('a[href*="/video/"]')].slice(0, limit);
          const items = links.map((a) => {
            const card = a.closest("li") || a;
            const txt = (card.innerText || a.innerText || "").trim();
            const lines = txt.split("\\n").map((s) => s.trim()).filter(Boolean);
            return {
              title: lines[0] || txt.slice(0, 100),
              excerpt: lines.slice(0, 3).join(" · "),
              url: a.href,
              author: lines.find((l) => l.startsWith("@"))?.slice(1) || null,
            };
          }).filter((x) => x.url && x.title);
          return { bodySample, items };
        }
        """
        return url, js_fn

    # Default: Sogou WeChat MP search (`wechat_mp`)
    url = f"https://weixin.sogou.com/weixin?type=2&query={q_enc}"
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
    return url, js_fn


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
    target_url, extractor_fn = _build_target_url_and_extractor(route)
    space_name = f"omnireach-{ctx.run_id[-6:]}-{route.platform}"

    round1_js = f"""
const task = await createTaskSpace({json.dumps(space_name)});
const page = task.page("p1");
await page.goto({json.dumps(target_url)});
try {{
  await page.waitForFunction(
    () => (document.body?.innerText || "").trim().length > 140 || document.querySelectorAll("article, section.note-item, ul.news-list > li, a[href*='/video/']").length > 0,
    undefined,
    {{ timeout: 4000 }}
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
        if any(p in cur_url.lower() for p in ("/login", "i/flow/login", "passport", "signin")):
            return AdapterResponse(raw_text=body_sample, error_status=AttemptStatus.AUTH_REQUIRED, error_detail=f"Redirected to login URL: {cur_url}")
        gate_st, gate_msg = inspect_raw_for_false_200(body_sample)
        if gate_st:
            return AdapterResponse(raw_text=body_sample, error_status=gate_st, error_detail=gate_msg)
        # Also detect generic sign-in walls on X / Xiaohongshu / Douyin when 0 cards mounted
        if any(w in body_sample for w in ("Sign in to X", "Log in to X", "登录后查看", "登录探索更多", "扫码登录", "验证码")):
            return AdapterResponse(raw_text=body_sample, error_status=AttemptStatus.AUTH_REQUIRED, error_detail="Browser session not logged in on target site")
        explicit_zero = any(z in body_sample for z in ("没有找到", "未找到相关", "No results for", "换个词试试"))
        if not explicit_zero:
            return AdapterResponse(
                raw_text=body_sample,
                error_status=AttemptStatus.AUTH_REQUIRED if len(body_sample.strip()) < 140 else AttemptStatus.PARSE_DRIFT,
                error_detail="SPA search view yielded 0 cards without explicit empty-state marker (likely unauthenticated)",
            )

    items: list[EvidenceItem] = []
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        items.append(
            build_evidence_item(
                platform=route.platform,
                url=str(r.get("url") or ""),
                title=str(r.get("title") or ""),
                excerpt=str(r.get("excerpt") or ""),
                author_name=str(r.get("author") or "") or None,
                published_at=r.get("published_at"),
                raw_metrics={"likes": r.get("likes")},
                evidence_grade=EvidenceGrade.PLATFORM_META,
            )
        )
    return AdapterResponse(raw_text=body_sample or raw, items=items, explicitly_empty=(len(raw_rows) == 0))
