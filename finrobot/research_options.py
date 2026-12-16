"""Optional, persisted inputs and outputs for an equity research run."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

Focus = Literal["profitability", "cash_flow", "valuation", "risk", "competition"]


class ValuationScenario(BaseModel):
    """Optional decimal rates scoped to one research run, never global settings."""

    risk_free_rate: float | None = Field(default=None, ge=0, le=0.15)
    equity_risk_premium: float | None = Field(default=None, ge=0, le=0.15)
    terminal_growth_rate: float | None = Field(default=None, ge=0, le=0.05)


class ResearchRequirements(BaseModel):
    valuation: ValuationScenario | None = None
    detail: Literal["concise", "standard", "detailed"] = "standard"
    focus: list[Focus] = Field(default_factory=list, max_length=5)
    question: str = Field(default="", max_length=1500)
    value_investing_review: bool = True

    @field_validator("question")
    @classmethod
    def strip_question(cls, value: str) -> str:
        return value.strip()

    @property
    def needs_analysis(self) -> bool:
        return bool(self.focus or self.question)


class ModelSnapshot(BaseModel):
    provider: str
    model: str


class ResearchEvidence(BaseModel):
    label: str
    value: int | float | str
    unit: str = ""
    source: str


class ResearchFinding(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    evidence: list[str] = Field(min_length=1, max_length=8)


class FocusedAnalysis(BaseModel):
    findings: list[ResearchFinding] = Field(default_factory=list, max_length=10)
    evidence: dict[str, ResearchEvidence] = Field(default_factory=dict)
    gaps: list[str] = Field(default_factory=list, max_length=16)
