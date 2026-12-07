"""A 股识别与计价币种 —— 全局唯一判定入口。

为什么需要这个模块
==================
引擎的原生口径是美股：数据层 FX 归一化到 USD、估值层按 USD 计价、artifact
按 ``quote_currency`` 打符号。A 股是「人民币财报 + 人民币报价」的**同币种本地
上市**，与美股（USD/USD）和 ADR（USD/TWD）都不同：

- 美股：reporting=USD, quote=USD → 引擎 fast path，无需换算；
- ADR ：reporting=TWD, quote=USD → 必须换算成单一币种才能算倍数；
- A 股：reporting=CNY, quote=CNY → 本身就是单一币种，**换算成 USD 反而引入
  一个不必要的汇率误差**，并让报告里出现「人民币财报 × 美元目标价」的混用。

用户要求「计价逻辑改为人民币计价，统一币种、金额单位和展示格式，避免混用
币种」。本模块提供这一口径的**唯一判定函数**，让数据层、估值层、artifact、
路由各自调用同一个答案，避免各处各写一套正则后再次漂移（此前 provider 与
引擎字段契约不一致已经造成过静默降级）。

设计约束
========
- 纯函数、无 IO、无第三方依赖，可被 compute / data / artifact / routes 任意层
  导入而不产生循环引用（ADR-0005 leaf 层约束）。
- 「是不是 A 股」与「用什么币种计价」是两件事，但在这里一起给出，因为后者
  完全由前者决定（A股 → CNY，非A股 → 引擎既有的 USD canonical）。
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Iterator

# 计价币种：A 股全程人民币，不做 USD 折算。
CNY = "CNY"
USD = "USD"

# A 股代码形态。刻意与 ``eastmoney_provider.parse_a_share`` 保持同一套写法：
#   600519 / 600519.SH / 600519.SS / SH600519 / SH.600519 / 000505.SZ / 300760.SZ
# 沪深北三个交易所的后缀与前缀都认，避免「用户输入 600519.SH、引擎内部记
# 600519.SS」这类同一标的两种写法导致判定分叉。
_A_SHARE_RE = re.compile(
    r"^(?:(?:SH|SZ|BJ|SS)\.)?(\d{6})(?:\.(?:SH|SZ|BJ|SS))?$"
    r"|^(?:SH|SZ|BJ|SS)(\d{6})$",
    re.IGNORECASE,
)


def a_share_code(ticker: str | None) -> str | None:
    """返回 6 位 A 股代码；非 A 股返回 ``None``。

    这是判定链的最底层：任何「是不是 A 股」的判断都必须经过它，不要在调用
    方重复写正则 —— 正则一旦分叉，同一个标的就会在数据层被当成 A 股、在估值
    层被当成美股，产生最难排查的那类静默错误。
    """
    if not ticker:
        return None
    m = _A_SHARE_RE.match(str(ticker).strip().upper())
    if not m:
        return None
    return m.group(1) or m.group(2)


def is_a_share(ticker: str | None) -> bool:
    """``ticker`` 是否为 A 股标的。"""
    return a_share_code(ticker) is not None


def pricing_currency(ticker: str | None) -> str:
    """该标的的计价币种：A 股 ``CNY``，其余 ``USD``（引擎既有 canonical）。

    这是「统一币种」的单点答案。估值层据此决定是否执行 FX 归一化，artifact
    据此选符号与金额单位，路由据此决定是否把价格折成 USD 再比较。
    """
    return CNY if is_a_share(ticker) else USD


def needs_usd_normalization(ticker: str | None) -> bool:
    """是否需要走引擎既有的「归一化到 USD」路径。

    A 股返回 ``False``：它的 reporting 与 quote 本来就同为 CNY，已经是单一
    币种，再折一次只会把汇率误差引进每一个倍数里，并让报告出现人民币财报配
    美元目标价的混用。
    """
    return not is_a_share(ticker)


# ── 计价符号与金额展示（单一入口） ──────────────────────────────────────────
#
# 为什么用 ContextVar 而不是给每个算子加 currency 参数
# ----------------------------------------------------
# 引擎里「$」出现在几十处 warning / 叙事 / prompt 字符串中，分布在 compute、
# pipelines、analysis 三层。把币种逐个传参意味着改动上百个函数签名，且任何
# 一处漏传都会让同一份报告里同时出现 ¥ 与 $ —— 恰恰是用户要求消除的「混用
# 币种」。ContextVar 让 pipeline 入口设一次、全链路只读，既零侵入又能保证
# 单次运行内口径一致；默认值为 USD，未设置时行为与改造前完全相同，不会影响
# 任何既有调用方与测试。
#
# 线程/协程安全：一次 run 对应一个 ticker，contextvar 在 asyncio task 之间
# 天然隔离（每个 task 复制一份 context），不会串味。

_PRICING_CURRENCY: ContextVar[str] = ContextVar("finrobot_pricing_currency", default=USD)

# 符号表只覆盖引擎会真实产出的币种；未知币种回落到代码本身，避免打印一个
# 错误符号误导读者。
_CURRENCY_SYMBOLS: dict[str, str] = {
    "CNY": "¥",
    "USD": "$",
    "HKD": "HK$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "TWD": "NT$",
    "KRW": "₩",
}

# 这些币种习惯用「万亿 / 亿 / 万」而不是 T / B / M（中文读者对 3.2 万亿 的
# 直觉远强于 $3.2T）。与 artifact/field_registry 的口径保持一致。
_CJK_UNIT_CURRENCIES = frozenset({"CNY", "HKD", "TWD", "JPY", "KRW"})

# 公开别名：pipelines/_helpers 的白名单格式化需要判断「这个币种是否用中文单位」。
CJK_UNIT_CURRENCIES = _CJK_UNIT_CURRENCIES


def set_pricing_currency(code: str) -> Token[str]:
    """设定本次运行的计价币种，返回 token 供 ``reset_pricing_currency`` 复原。"""
    return _PRICING_CURRENCY.set((code or USD).upper())


def reset_pricing_currency(token: Token[str]) -> None:
    """复原 ``set_pricing_currency`` 之前的币种。"""
    _PRICING_CURRENCY.reset(token)


@contextmanager
def pricing_currency_for(ticker: str | None) -> Iterator[str]:
    """按 ticker 自动设定计价币种的上下文管理器（A 股 CNY，其余 USD）。"""
    code = pricing_currency(ticker)
    token = _PRICING_CURRENCY.set(code)
    try:
        yield code
    finally:
        _PRICING_CURRENCY.reset(token)


def current_pricing_currency() -> str:
    """当前运行的计价币种（未设定时为 USD，与改造前行为一致）。"""
    return _PRICING_CURRENCY.get()


def currency_symbol(code: str | None = None) -> str:
    """计价符号：``¥`` / ``$`` / ``HK$``……未知币种原样返回代码。"""
    c = (code or current_pricing_currency() or USD).upper()
    return _CURRENCY_SYMBOLS.get(c, c)


def money(value: float | None, decimals: int = 2) -> str:
    """带计价符号的金额，如 ``¥12.34`` / ``$12.34``。

    None 返回 ``—``（绝不打印 ``$None``，也不把缺失值伪装成 ``$0.00``）。
    """
    if value is None:
        return "—"
    return f"{currency_symbol()}{value:,.{decimals}f}"


def money_compact(value: float | None, decimals: int = 2) -> str:
    """带计价符号的紧凑金额。

    中文币种用「万亿 / 亿 / 万」，其余保持 T / B / M / K —— 与前端
    ``formatCompactNumber`` 及 ``artifact/field_registry._fmt_abs_currency``
    完全同口径，避免同一数字在正文与表格里读成两种规模。
    """
    if value is None:
        return "—"
    code = current_pricing_currency()
    sym = currency_symbol(code)
    abs_val = abs(value)
    sign = "-" if value < 0 else ""
    if code in _CJK_UNIT_CURRENCIES:
        if abs_val >= 1e12:
            return f"{sign}{sym}{abs_val / 1e12:,.{decimals}f}万亿"
        if abs_val >= 1e8:
            return f"{sign}{sym}{abs_val / 1e8:,.{decimals}f}亿"
        if abs_val >= 1e4:
            return f"{sign}{sym}{abs_val / 1e4:,.{decimals}f}万"
        return f"{sign}{sym}{abs_val:,.{decimals}f}"
    if abs_val >= 1e12:
        return f"{sign}{sym}{abs_val / 1e12:,.{decimals}f}T"
    if abs_val >= 1e9:
        return f"{sign}{sym}{abs_val / 1e9:,.{decimals}f}B"
    if abs_val >= 1e6:
        return f"{sign}{sym}{abs_val / 1e6:,.{decimals}f}M"
    if abs_val >= 1e3:
        return f"{sign}{sym}{abs_val / 1e3:,.1f}K"
    return f"{sign}{sym}{abs_val:,.{decimals}f}"
