"""Adapter registry mapping provider IDs to OmniReach v3.0 (Phase 1 + Phase 2) execution callables."""
from __future__ import annotations

from typing import Callable

from omnireach.adapters.bilibili_adapter import run_bili_cli
from omnireach.adapters.browser_gear import run_ego_browser
from omnireach.adapters.declarative import (
    run_aihot,
    run_declarative_provider,
    run_exa_mcp,
    run_jina_reader,
)
from omnireach.adapters.douyin_adapter import run_opencli_bridge_douyin
from omnireach.adapters.github_adapter import run_gh_cli, run_opencli_public_github
from omnireach.adapters.hn_adapter import run_hn_algolia, run_opencli_public_hn
from omnireach.adapters.social_extra_adapter import (
    run_opencli_bridge_reddit,
    run_opencli_bridge_weibo,
    run_opencli_bridge_xiaoyuzhou,
    run_opencli_bridge_zhihu,
    run_opencli_public_reddit,
    run_opencli_public_v2ex,
    run_v2ex_public,
)
from omnireach.adapters.tophub_adapter import run_dailyhot, run_tophub_api
from omnireach.adapters.wechat_adapter import run_opencli_bridge_wechat
from omnireach.adapters.wechat_channels_adapter import run_wx_downloader_bridge
from omnireach.adapters.x_adapter import (
    run_follow_builders,
    run_opencli_bridge_x,
    run_twitter_cli,
)
from omnireach.adapters.xhs_adapter import run_opencli_bridge_xhs
from omnireach.adapters.youtube_adapter import run_opencli_bridge_youtube, run_yt_dlp
from omnireach.models import AttemptStatus, CompiledRoute
from omnireach.runtime import AdapterResponse, ExecutionContext


def _dispatch_opencli_public(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    if route.platform == "github":
        return run_opencli_public_github(route, ctx)
    if route.platform == "hn":
        return run_opencli_public_hn(route, ctx)
    if route.platform == "reddit":
        return run_opencli_public_reddit(route, ctx)
    if route.platform == "v2ex":
        return run_opencli_public_v2ex(route, ctx)
    return AdapterResponse(
        error_status=AttemptStatus.PROTOCOL_BROKEN,
        error_detail=f"Unsupported opencli_public platform: {route.platform}",
    )


def _dispatch_opencli_bridge(route: CompiledRoute, ctx: ExecutionContext) -> AdapterResponse:
    dispatch = {
        "x": run_opencli_bridge_x,
        "xiaohongshu": run_opencli_bridge_xhs,
        "wechat_mp": run_opencli_bridge_wechat,
        "douyin": run_opencli_bridge_douyin,
        "youtube": run_opencli_bridge_youtube,
        "reddit": run_opencli_bridge_reddit,
        "zhihu": run_opencli_bridge_zhihu,
        "weibo": run_opencli_bridge_weibo,
        "xiaoyuzhou": run_opencli_bridge_xiaoyuzhou,
    }
    fn = dispatch.get(route.platform)
    if fn is None:
        return AdapterResponse(
            error_status=AttemptStatus.PROTOCOL_BROKEN,
            error_detail=f"Unsupported opencli_bridge platform: {route.platform}",
        )
    return fn(route, ctx)


def build_default_adapters() -> dict[str, Callable[[CompiledRoute, ExecutionContext], AdapterResponse]]:
    return {
        "aihot": run_aihot,
        "exa_mcp": run_exa_mcp,
        "jina_reader": run_jina_reader,
        "gh_cli": run_gh_cli,
        "hn_algolia": run_hn_algolia,
        "bili_cli": run_bili_cli,
        "yt_dlp": run_yt_dlp,
        "v2ex_public": run_v2ex_public,
        "wx_downloader": run_wx_downloader_bridge,
        "tophub_api": run_tophub_api,
        "dailyhot": run_dailyhot,
        "opencli_public": _dispatch_opencli_public,
        "opencli_bridge": _dispatch_opencli_bridge,
        "ego_browser": run_ego_browser,
        "follow_builders": run_follow_builders,
        "twitter_cli": run_twitter_cli,
        "__declarative__": run_declarative_provider,
    }
