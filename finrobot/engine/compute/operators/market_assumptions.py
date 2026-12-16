"""Scenario inputs. Never represent static assumptions as a market observation."""
from __future__ import annotations

import math

_KEYS = ("risk_free_rate", "equity_risk_premium", "terminal_growth_rate")
_CNY_SCENARIO = (0.02, 0.055, 0.02)


def resolve_rates(
    ashare: bool,
    overrides: tuple[float | None, float | None, float | None],
    defaults: tuple[float, float, float],
) -> tuple[float, float, float, dict[str, str]]:
    rates = []
    sources = {}
    for i, key in enumerate(_KEYS):
        if overrides[i] is not None:
            value, source = overrides[i], "本次研究设定" if ashare else "model input"
        elif ashare:
            value, source = _CNY_SCENARIO[i], "人民币情景假设，非实时市场数据"
        else:
            value, source = defaults[i], ("US Treasury assumption", "Damodaran implied ERP", "US nominal growth assumption")[i]
        if not math.isfinite(value) or not 0 <= value <= (0.15, 0.15, 0.05)[i]:
            raise ValueError(f"Invalid {key}: use a decimal fraction")
        sources[key] = f"{value:.2%} ({source})"
        rates.append(value)
    return rates[0], rates[1], rates[2], sources
