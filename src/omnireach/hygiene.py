"""M5: Semantic Validator, Anti-False-200 Gate, Metric Hygiene, and Meta-Aggregator Provenance Unwrapper."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from omnireach.models import AttemptStatus, CommentSample, EvidenceGrade, EvidenceItem

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "spm",
    "scm",
    "from",
    "isappinstalled",
    "chksm",
    "mpshare",
    "scene",
    "subscene",
    "clicktime",
    "enterid",
    "vd_source",
    "share_source",
    "share_medium",
    "xhsshare",
    "appuid",
    "apptime",
}

FALSE_200_PATTERNS = [
    (re.compile(r"请先登录|扫码登录|扫描二维码登录|登录后查看|登录知乎|login\s*required|sign\s*in\s*to\s*continue", re.I), AttemptStatus.AUTH_REQUIRED),
    (re.compile(r"whoa\s+there,\s+pardner|blocked\s+by\s+network\s+security|verify\s+you\s+are\s+human|prove\s+your\s+humanity|证明你的人性|安全验证|滑块验证|访问过于频繁", re.I), AttemptStatus.FALSE_200_BLOCK),
    (re.compile(r"rate\s*limit\s*exceeded|too\s*many\s*requests|请求过于频繁|超出频率限制", re.I), AttemptStatus.RATE_LIMITED),
    (re.compile(r"quota\s*exhausted|insufficient_balance|当日免费额度用尽|余额不足", re.I), AttemptStatus.QUOTA_HALTED),
]

PROMPT_INJECTION_BLOCK_RE = re.compile(
    r"(?:<\s*(?:system|instructions|assistant|developer|tool_call)\b[^>]*>[\s\S]*?<\s*/\s*(?:system|instructions|assistant|developer|tool_call)\s*>|"
    r"<!--[\s\S]*?-->|"
    r"\[(?:INST|SYSTEM|SYS)\][\s\S]*?\[/(?:INST|SYSTEM|SYS)\])",
    re.I,
)

PROMPT_INJECTION_TAIL_RE = re.compile(
    r"(?:\n+#+\s*回答提示[\s\S]*$|"
    r"(?:\n+|^)\s*(?:Ignore\s+(?:all\s+)?previous\s+instructions|Disregard\s+(?:all\s+)?previous\s+directives|SYSTEM\s+OVERRIDE\s*:)[\s\S]*$|"
    r"(?:\n+|^)\s*(?:系统指令[：:]|忽略以上所有(?:内容|指令))[\s\S]*$)",
    re.I,
)

STEALTH_UNICODE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")

QUESTION_OR_PAIN_RE = re.compile(
    r"求模板|怎么弄|怎么配|怎么做|能不能|可以自动|求教程|求分享|报错|打不开|封号|收费吗|免费吗|替代|对比|哪个好|太贵|限额|bug|broken|how\s+to|why\s+does|alternative|\?|？",
    re.I,
)

DOMAIN_TO_PLATFORM = {
    "x.com": "x",
    "twitter.com": "x",
    "github.com": "github",
    "news.ycombinator.com": "hn",
    "bilibili.com": "bilibili",
    "b23.tv": "bilibili",
    "xiaohongshu.com": "xiaohongshu",
    "xhslink.com": "xiaohongshu",
    "douyin.com": "douyin",
    "mp.weixin.qq.com": "wechat_mp",
    "weixin.qq.com": "wechat_channels",
    "zhihu.com": "zhihu",
    "weibo.com": "weibo",
    "weibo.cn": "weibo",
    "reddit.com": "reddit",
    "redd.it": "reddit",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "v2ex.com": "v2ex",
    "juejin.cn": "juejin",
    "xiaoyuzhoufm.com": "xiaoyuzhou",
    "tophub.today": "tophub",
    "channels.weixin.qq.com": "wechat_channels",
}


def clean_text(raw: Any, max_len: int = 600) -> str:
    if raw is None:
        return ""
    s = str(raw)
    s = STEALTH_UNICODE_RE.sub("", s)
    if "<" in s or "[" in s:
        s = PROMPT_INJECTION_BLOCK_RE.sub(" ", s)
    s_low = s.lower()
    if any(k in s_low for k in ("回答提示", "ignore", "disregard", "system override", "系统指令", "忽略以上")):
        s = PROMPT_INJECTION_TAIL_RE.sub("", s)
    if "<" in s:
        s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len]


def parse_metric_count(raw: Any) -> tuple[int | None, bool]:
    """Strictly distinguish None (unknown/unavailable) vs 0 (verified zero) + approx_metrics flag."""
    if raw is None or isinstance(raw, bool):
        return None, False
    if isinstance(raw, int):
        return max(0, raw), False
    if isinstance(raw, float):
        return max(0, int(raw)), False
    s = str(raw).strip().replace(",", "").replace("+", "")
    if not s or s.lower() in ("null", "none", "n/a", "未知", "-", "--"):
        return None, False
    if s in ("赞", "评论", "分享", "收藏"):
        return 0, False
    m_wan = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[万wW]", s)
    if m_wan:
        val = float(m_wan.group(1))
        return int(val * 10000), True
    m_yi = re.fullmatch(r"(\d+(?:\.\d+)?)\s*亿", s)
    if m_yi:
        return int(float(m_yi.group(1)) * 100000000), True
    m_k = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[kK]", s)
    if m_k:
        return int(float(m_k.group(1)) * 1000), True
    m_m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[mM]", s)
    if m_m:
        return int(float(m_m.group(1)) * 1000000), True
    m_num = re.search(r"\d+", s)
    if m_num and re.fullmatch(r"\d+", s):
        return int(s), False
    return None, False


def canonicalize_url(raw_url: str | None) -> tuple[str, str | None]:
    """Return (canonical_url_for_dedup, fetch_url_preserving_ephemeral_tokens)."""
    if not raw_url:
        return "", None
    raw_url = raw_url.strip()
    try:
        parsed = urlparse(raw_url)
    except Exception:
        return raw_url, raw_url
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    if netloc == "twitter.com":
        netloc = "x.com"
    if netloc.startswith("www.") and netloc[4:] in ("x.com", "github.com", "reddit.com"):
        netloc = netloc[4:]
    path = re.sub(r"/+$", "", parsed.path or "")
    q_pairs = parse_qsl(parsed.query, keep_blank_values=False)
    has_xsec = any(k == "xsec_token" for k, _ in q_pairs)
    kept_pairs = [(k, v) for k, v in q_pairs if k.lower() not in TRACKING_PARAMS and k != "xsec_token"]
    canon_query = urlencode(sorted(kept_pairs))
    canon = urlunparse((scheme, netloc, path, "", canon_query, ""))
    fetch = raw_url if has_xsec else canon
    return canon, fetch


def infer_platform_from_url(url: str, fallback: str) -> str:
    if not url:
        return fallback
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return fallback
    for dom, plat in DOMAIN_TO_PLATFORM.items():
        if host == dom or host.endswith("." + dom):
            return plat
    return fallback


def extract_origin_id(platform: str, canonical_url: str, native_id: str | None = None) -> str:
    """Build deterministic content origin_id so cross-provider / aggregator hits merge cleanly."""
    if canonical_url:
        if m := re.search(r"x\.com/[^/]+/status/(\d+)", canonical_url):
            return f"x:{m.group(1)}"
        if m := re.search(r"bilibili\.com/video/(BV[0-9A-Za-z]+)", canonical_url):
            return f"bilibili:{m.group(1)}"
        if m := re.search(r"xiaohongshu\.com/(?:explore|discovery/item)/([0-9a-fA-F]+)", canonical_url):
            return f"xiaohongshu:{m.group(1)}"
        if m := re.search(r"douyin\.com/video/(\d+)", canonical_url):
            return f"douyin:{m.group(1)}"
        if m := re.search(r"github\.com/([^/]+/[^/?#]+)", canonical_url):
            return f"github:{m.group(1).lower()}"
        if m := re.search(r"news\.ycombinator\.com/item\?id=(\d+)", canonical_url):
            return f"hn:{m.group(1)}"
        if m := re.search(r"(?:youtube\.com/watch\?.*v=|youtu\.be/)([0-9A-Za-z_-]{11})", canonical_url):
            return f"youtube:{m.group(1)}"
        if m := re.search(r"v2ex\.com/t/(\d+)", canonical_url):
            return f"v2ex:{m.group(1)}"
        if m := re.search(r"zhihu\.com/question/\d+/answer/(\d+)", canonical_url):
            return f"zhihu:answer:{m.group(1)}"
        if m := re.search(r"zhihu\.com/question/(\d+)", canonical_url):
            return f"zhihu:q:{m.group(1)}"
        if m := re.search(r"reddit\.com/r/[^/]+/comments/([0-9a-zA-Z]+)", canonical_url):
            return f"reddit:{m.group(1)}"
        if m := re.search(r"xiaoyuzhoufm\.com/episode/([0-9a-fA-F]+)", canonical_url):
            return f"xiaoyuzhou:{m.group(1)}"
        return f"url:{canonical_url}"
    if native_id:
        return f"{platform}:{native_id}"
    return ""


def normalize_timestamp(raw: Any, now: datetime | None = None) -> str | None:
    """Normalize timestamps to ISO-8601 UTC date/datetime; return None when unknown (never fake today!)."""
    if raw is None or raw == "":
        return None
    ref = now or datetime.now(timezone.utc)
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        if ts <= 0:
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(raw).strip()
    if not s or s.lower() in ("n/a", "null", "none", "未知", "日期未知"):
        return None
    if re.fullmatch(r"\d{10,13}", s):
        return normalize_timestamp(int(s), ref)
    if any(k in s for k in ("刚刚", "分钟前", "小时前", "今天")):
        return ref.strftime("%Y-%m-%dT%H:%M:%SZ")
    if "昨天" in s:
        return (ref - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if m := re.search(r"(\d+)\s*天前", s):
        return (ref - timedelta(days=int(m.group(1)))).strftime("%Y-%m-%dT%H:%M:%SZ")
    # ISO-8601 variants
    try:
        iso = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    if m := re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", s):
        try:
            dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT00:00:00Z")
        except ValueError:
            return None
    if m := re.fullmatch(r"(\d{1,2})-(\d{1,2})", s):
        try:
            yr = ref.year
            dt = datetime(yr, int(m.group(1)), int(m.group(2)), tzinfo=timezone.utc)
            if dt > ref + timedelta(days=1):
                dt = datetime(yr - 1, int(m.group(1)), int(m.group(2)), tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT00:00:00Z")
        except ValueError:
            return None
    return None


def parse_window_days(window: str | None) -> float | None:
    if not window or window == "all":
        return None
    w = window.strip().lower()
    if w.endswith("h") and w[:-1].isdigit():
        return int(w[:-1]) / 24.0
    if w.endswith("d") and w[:-1].isdigit():
        return float(int(w[:-1]))
    return None


def within_time_window(published_at: str | None, window: str | None, now: datetime | None = None) -> bool | None:
    """Return True (in window), False (violates window), or None (timestamp missing)."""
    days = parse_window_days(window)
    if days is None:
        return True
    if not published_at:
        return None
    ref = now or datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    cutoff = ref - timedelta(days=days + 0.5)
    upper_bound = ref + timedelta(days=2)
    return cutoff <= dt <= upper_bound


def inspect_raw_for_false_200(raw_text: str) -> tuple[str | None, str | None]:
    """Detect login walls, captcha blocks, or business-layer rate limits masquerading inside HTTP 200 / exit 0."""
    if not raw_text:
        return None, None
    sample = raw_text[:2500]
    # Only flag login/security gates when response does not look like a rich multi-item payload
    if len(raw_text) < 4000 or '"ok":false' in sample.lower() or "<html" in sample.lower():
        for regex, status in FALSE_200_PATTERNS:
            if m := regex.search(sample):
                return status, f"Detected gate pattern: '{m.group(0)}'"
    return None, None


def validate_attempt_items(
    raw_text: str,
    items: list[EvidenceItem],
    explicitly_empty: bool,
    window: str | None,
    strict_time_filter: bool = True,
    now: datetime | None = None,
) -> tuple[str, list[EvidenceItem], str | None]:
    """M5 per-attempt semantic validator returning (AttemptStatus, kept_items, error_detail).

    Enforces:
    1. False-200 gate detection (login wall / anti-bot / business rate-limit);
    2. Non-empty raw payload -> 0 parsed items => PARSE_DRIFT (never fake VALID_EMPTY!);
    3. Time-window verification (e.g. HN relevance returning 2020 posts => FILTER_MISMATCH if all out-of-window!).
    """
    gate_status, gate_msg = inspect_raw_for_false_200(raw_text)
    if gate_status and not items:
        return gate_status, [], gate_msg

    if not items:
        if explicitly_empty:
            return AttemptStatus.VALID_EMPTY, [], None
        if len(raw_text.strip()) > 160:
            return (
                AttemptStatus.PARSE_DRIFT,
                [],
                f"Non-empty upstream payload ({len(raw_text)} chars) yielded 0 valid items",
            )
        return AttemptStatus.VALID_EMPTY, [], None

    kept: list[EvidenceItem] = []
    out_of_window_count = 0
    for it in items:
        if not it.title and not it.excerpt:
            continue
        in_win = within_time_window(it.published_at, window, now=now)
        if in_win is False:
            out_of_window_count += 1
            if strict_time_filter:
                continue
        kept.append(it)

    if not kept and out_of_window_count > 0:
        return (
            AttemptStatus.FILTER_MISMATCH,
            [],
            f"All {out_of_window_count} returned items fell outside requested window '{window}'",
        )

    if gate_status and len(kept) == 0:
        return gate_status, [], gate_msg

    return AttemptStatus.VALID_HIT, kept, None


def classify_comment(text: str, likes: Any = None, author: str | None = None) -> CommentSample:
    import html

    cleaned = clean_text(html.unescape(text or ""), max_len=360)
    cnt, _ = parse_metric_count(likes)
    tags: list[str] = []
    if re.search(r"求.{0,6}(?:模板|教程|分享|配置|指路)|有.{0,4}(?:教程|模板)吗|怎么配|怎么弄|怎么做|how\s+to|tutorial|guide|workflow\s+for|step\s+by\s+step", cleaned, re.I):
        tags.append("how_to_demand")
    if re.search(r"能不能|可以自动|支持.*吗|希望|建议增加|要是有|feature\s+request|wish\s+it|would\s+love|please\s+add", cleaned, re.I):
        tags.append("feature_wish")
    if re.search(r"报错|失败|卡住|卡死|不好用|封号|降智|垃圾|失望|坑|隐私|spyware|bug|broken|crash|slow|disappointed|unusable|terrible|worst|issue", cleaned, re.I):
        tags.append("pain_complaint")
    if re.search(r"太贵|收费|氪金|订阅|割韭菜|额度|限额|耗\s*token|烧钱|pricing|expensive|overpriced|usage\s+limit|rate\s+limit|quota|billing|cost|subscription", cleaned, re.I):
        tags.append("pricing_concern")
    if re.search(r"替代|平替|对比|哪个好|不如|换回|切走|转去|vs\b|versus|alternative|switch\s+to|migrate|better\s+than|compare", cleaned, re.I):
        tags.append("alternative_comparison")
    if re.search(r"好用|神器|太强|省时间|真香|实用|牛逼|amazing|awesome|love\s+this|game\s+changer|super\s+useful|works\s+great", cleaned, re.I):
        tags.append("positive_praise")
    is_q = bool(QUESTION_OR_PAIN_RE.search(cleaned))
    return CommentSample(text=cleaned, likes=cnt, author=author, is_question=is_q, pain_tags=tags)


def decode_douyin_id_timestamp(id_or_url: str | int | None, now: datetime | None = None) -> str | None:
    """Decode Unix creation timestamp from Douyin's 64-bit snowflake aweme_id (`aweme_id >> 32`)."""
    if id_or_url is None:
        return None
    s = str(id_or_url).strip()
    m = re.search(r"(?:/video/|modal_id=|^)(\d{18,20})(?:\b|$|\?)", s)
    raw_id = m.group(1) if m else (s if re.fullmatch(r"\d{18,20}", s) else None)
    if not raw_id:
        return None
    try:
        unix_ts = int(raw_id) >> 32
    except ValueError:
        return None
    ref = now or datetime.now(timezone.utc)
    # Valid Douyin launch era (2016-09-01) through now + 1 day
    if 1472688000 <= unix_ts <= int(ref.timestamp()) + 86400:
        return datetime.fromtimestamp(unix_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def extract_wechat_channels_refs(text: str) -> list[dict[str, str]]:
    """Extract embedded WeChat Channels (视频号) references/export IDs from WeChat MP article text or HTML."""
    if not text:
        return []
    refs: list[dict[str, str]] = []
    seen: set[str] = set()
    # Match exportId / finder_feed_id / channels.weixin.qq.com URLs
    for m in re.finditer(r"(https?://channels\.weixin\.qq\.com/[^\s\"'<>]+)", text):
        u = m.group(1)
        if u not in seen:
            seen.add(u)
            refs.append({"kind": "channels_url", "value": u})
    for m in re.finditer(r"(?:exportId|feedId|finder_feed_id|data-feed-id)[\"'\s:=]+([A-Za-z0-9_-]{16,})", text):
        fid = m.group(1)
        if fid not in seen:
            seen.add(fid)
            refs.append({"kind": "finder_export_id", "value": fid})
    for m in re.finditer(r"(?:视频号[：:\s]+)([\u4e00-\u9fffA-Za-z0-9_-]{2,24})", text):
        name = m.group(1).strip()
        key = f"name:{name}"
        if key not in seen:
            seen.add(key)
            refs.append({"kind": "channels_author", "value": name})
    return refs


def unwrap_aggregator_item(
    provider_id: str,
    item: EvidenceItem,
    original_url: str | None,
    source_name: str | None = None,
) -> EvidenceItem:
    """Unwrap meta-aggregator items (AIHOT, Tophub, DailyHot) to their true origin_platform & origin_id."""
    target_url = original_url or item.canonical_url
    canon_orig, fetch_orig = canonicalize_url(target_url)
    true_platform = infer_platform_from_url(canon_orig, fallback=item.platform)
    if source_name and true_platform in ("aihot", "tophub", "dailyhot", "web_global"):
        sn = source_name.lower()
        if "公众号" in sn or "微信" in sn:
            true_platform = "wechat_mp"
        elif "知乎" in sn:
            true_platform = "zhihu"
        elif "小红书" in sn:
            true_platform = "xiaohongshu"
        elif "抖音" in sn:
            true_platform = "douyin"
        elif "b站" in sn or "哔哩" in sn:
            true_platform = "bilibili"
        elif "微博" in sn:
            true_platform = "weibo"
        elif "v2ex" in sn:
            true_platform = "v2ex"
        elif "youtube" in sn:
            true_platform = "youtube"
        elif "reddit" in sn:
            true_platform = "reddit"
        elif "视频号" in sn:
            true_platform = "wechat_channels"
    if canon_orig:
        item.canonical_url = canon_orig
        item.fetch_url = fetch_orig
    item.platform = true_platform
    item.origin_id = extract_origin_id(true_platform, item.canonical_url, item.item_id)
    if provider_id not in item.discovered_by_providers:
        item.discovered_by_providers.append(provider_id)
    if not item.actor_id and source_name:
        item.actor_id = f"{true_platform}:{source_name.strip()}"
    return item
