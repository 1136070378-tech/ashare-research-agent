"""每日荐股路由 —— ``GET /api/daily-picks``。

首页「每日荐股」模块的数据源：每天给出 5 只适合短线做 T 的 A 股，含代码、
名称、推荐理由、关键风险提示与更新时间。

口径与研报一致：全部金额为人民币；PE(TTM) 取东方财富估值表（与研报估值章节
同源），亏损一律置空且不入选。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from finrobot.engine.services.daily_picks import build_daily_picks, clear_daily_picks_cache

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/daily-picks", tags=["daily-picks"])


@router.get("")
async def daily_picks(refresh: bool = Query(False, description="忽略缓存强制重算")) -> dict:
    """当日 5 只适合短线做 T 的 A 股。

    失败返回 502 而不是空名单 —— 一份凑数或为空的结果会让首页模块显示成
    「今日无推荐」，那是误导而不是降级。
    """
    if refresh:
        clear_daily_picks_cache()
    try:
        result = await build_daily_picks(force_refresh=refresh)
    except Exception as exc:  # noqa: BLE001 — 统一转 502，保留原因便于排查
        logger.warning("每日荐股生成失败: %s", exc)
        raise HTTPException(status_code=502, detail=f"每日荐股生成失败：{exc}") from exc
    return result.to_dict()
