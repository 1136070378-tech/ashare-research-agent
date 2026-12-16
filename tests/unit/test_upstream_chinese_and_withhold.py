"""Standalone regression tests for upstream Chinese monetary parsing & C1b withhold fixes.

Kept in its own test module so upstream surgical fixes (B1, B2, B3, B5, B7) can be
reviewed or split into a separate collaborative PR cleanly.
"""

from __future__ import annotations

from datetime import datetime, timezone

from finrobot.artifact.contract import enforce_artifact_contract
from finrobot.artifact.models import (
    Artifact,
    ArtifactAssumptions,
    ArtifactComputeVersion,
    ArtifactInputs,
    ArtifactMeta,
    ArtifactOutputs,
)
from finrobot.artifact.summary_extractor import extract_tagline
from finrobot.engine.compute.operators.report_drift import detect_report_drift
from finrobot.engine.compute.operators.valuation_synthesis import (
    resolve_canonical_thesis,
    synthesize_valuations,
)
from finrobot.engine.models.financial import ThesisResult, ValuationMethod, ValuationSynthesis
from finrobot.engine.pipelines.equity_research import apply_canonical_override


def test_b1_narrative_reconciler_preserves_chinese_magnitudes_ranges_and_dividends():
    """B1: Chinese market caps, per-method ranges, weighted mid, and dividends are preserved,
    while genuine fabricated targets are still neutralized."""
    vs = ValuationSynthesis(
        methods=[
            ValuationMethod(name="comps_pb", low=25.13, mid=29.56, high=33.99, confidence=0.5, source="peer P/B"),
            ValuationMethod(name="comps_pe", low=41.41, mid=46.01, high=50.61, confidence=0.5, source="peer P/E"),
            ValuationMethod(name="residual_income", low=74.72, mid=87.90, high=101.09, confidence=0.6, source="RI"),
        ],
        weighted_price=54.73,
        current_price=42.85,
        upside_downside=0.744,
        confidence="medium",
        anchor_method="residual_income",
        target_low=74.72,
        target_high=101.09,
        valuation_withheld=False,
        financial_sector=True,
    )
    # Build a published-point canonical thesis (e.g. when methods don't breach 2x)
    from finrobot.engine.compute.operators.valuation_synthesis import CanonicalThesis

    canonical = CanonicalThesis(
        target=74.72,
        verdict="BUY",
        basis="Price ¥42.85 is below band [¥74.72, ¥101.09]",
        upside=0.744,
        valuation_withheld=False,
        confidence="medium",
    )
    thesis = ThesisResult(
        recommendation="BUY",
        price_target=74.72,
        price_target_basis=canonical.basis,
        tagline="招商银行目标价 ¥99.00",
        valuation_overview=(
            "comps_pb 中枢 ¥29.56（区间 ¥25.13–¥33.99），comps_pe 中枢 ¥46.01（区间 ¥41.41–¥50.61），"
            "方法加权中枢 ¥54.73，模型假设目标价 ¥99.00，负值EPS -$1.20。"
        ),
        competitor_analysis=(
            "规模谱系从 ¥4,101.36亿（兴业银行）到 ¥2.59万亿（农业银行）与 ¥2.21万亿（中国银行），"
            "外资同行市值 $3.41T。"
        ),
        news_summary="公司公告每10股派发¥10.43，每股分红¥2.02，但传言目标价¥120.00。",
        narrative="现价 ¥42.85，主目标价 ¥74.72。",
        catalysts=["分红实施"],
        risks=["净息差收窄"],
    )
    out = apply_canonical_override(thesis, canonical, vs)

    # Preserved legitimate Chinese magnitudes, per-method ranges, weighted mid, negative EPS, dividends
    assert "¥4,101.36亿" in (out.competitor_analysis or "")
    assert "¥2.59万亿" in (out.competitor_analysis or "")
    assert "¥2.21万亿" in (out.competitor_analysis or "")
    assert "$3.41T" in (out.competitor_analysis or "")
    assert "¥25.13–¥33.99" in (out.valuation_overview or "")
    assert "¥41.41–¥50.61" in (out.valuation_overview or "")
    assert "¥54.73" in (out.valuation_overview or "")
    assert "-$1.20" in (out.valuation_overview or "")
    assert "每10股派发¥10.43" in (out.news_summary or "")
    assert "每股分红¥2.02" in (out.news_summary or "")
    # Genuine fabricated point targets MUST STILL be neutralized!
    assert "¥99.00" not in (out.tagline or "")
    assert "¥99.00" not in (out.valuation_overview or "")
    assert "¥120.00" not in (out.news_summary or "")


def test_b5_report_drift_parses_chinese_scale_units_without_backtracking():
    """B5: ¥4,101.36亿 / ¥2.59万亿 / ¥10.43元 parse atomically instead of backtracking to ¥4,101 / ¥2 / ¥10."""
    text = (
        "同行市值涵盖 ¥4,101.36亿、¥2.59万亿与 ¥1.08万亿；"
        "中期拟派 ¥10.43元；另有虚构数字 ¥999.99元。"
    )
    leaves = [410_136_000_000.0, 2_590_000_000_000.0, 1_080_000_000_000.0, 10.43]
    drift = detect_report_drift(text, leaves)
    assert drift.total_dollar_amounts == 5
    # The 4 legitimate Chinese-suffixed values must match cleanly with zero truncation
    assert drift.unmatched_count == 1
    assert drift.orphan_count == 1
    assert drift.orphan_tokens == ["¥999.99元"]


def test_b2_b7_bank_ri_withholds_upfront_on_method_span_and_honest_basis():
    """B2/B7: Bank RI >2x method span withholds BEFORE thesis/committee/contract with accurate reason."""
    methods = [
        ValuationMethod(name="comps_pb", low=25.13, mid=29.56, high=33.99, confidence=0.5, source="peer P/B"),
        ValuationMethod(name="comps_pe", low=41.41, mid=46.01, high=50.61, confidence=0.5, source="peer P/E"),
        ValuationMethod(
            name="residual_income",
            low=74.72,
            mid=87.90,
            high=101.09,
            confidence=0.6,
            source="justified P/B (residual income), trailing ROE ±15% band",
            assumptions="cost of equity 8.2% · trailing ROE 13.4% · justified P/B 2.02× book ¥43.43",
        ),
    ]
    vs = synthesize_valuations(methods, current_price=42.85, financial_sector=True)
    canonical = resolve_canonical_thesis(vs, "600036.SS")

    assert vs.valuation_withheld is True
    assert vs.upside_downside is None
    assert canonical.valuation_withheld is True
    assert canonical.target is None
    assert canonical.upside is None
    assert canonical.verdict == "BUY"
    assert "method divergence" in canonical.basis.lower()
    assert "out of calibration" not in canonical.basis.lower()
    assert "no FY1 consensus ROE" in canonical.basis


def test_b3_contract_withhold_syncs_thesis_tagline_vs_and_value_review():
    """B3/A1: Late contract withhold scrubs thesis.tagline, synthesis flag, value review, and extract_tagline."""
    art = Artifact(
        id="art_test_cmb",
        ticker="600036.SS",
        type="equity_research",
        inputs=ArtifactInputs(data_source="eastmoney", data_fetched_at=datetime.now(timezone.utc), raw_data={}),
        assumptions=ArtifactAssumptions(parameters={}),
        compute_version=ArtifactComputeVersion(version="0.5.2", formula_id="equity_research_v1"),
        outputs=ArtifactOutputs(
            structured={
                "thesis": {
                    "recommendation": "BUY",
                    "price_target": 74.72,
                    "price_target_basis": "Price ¥42.85 is below band [¥74.72, ¥101.09]; target = nearest edge ¥74.72 (BUY).",
                    "tagline": "招商银行 · 剩余收益锚 ¥74.72，隐含 +74.4% 上行",
                },
                "valuation_synthesis": {
                    "current_price": 42.85,
                    "valuation_withheld": False,
                    "upside_downside": 0.744,
                    "methods": [
                        {"name": "comps_pb", "low": 25.13, "mid": 29.56, "high": 33.99, "confidence": 0.5},
                        {"name": "residual_income", "low": 74.72, "mid": 87.90, "high": 101.09, "confidence": 0.6},
                    ],
                },
                "value_investing_review": {
                    "stance_guidance": [
                        {"profile": "balanced", "label": "稳健型", "action": "观察", "condition": "等待", "valuation_reference": "参考主研报估值区间：74.72–101.09"},
                    ],
                    "evidence_registry": {
                        "valuation.synthesis": {"id": "valuation.synthesis", "label": "估值", "value": "隐含空间 +74.4%"},
                    },
                    "warnings": [],
                },
            },
            llm_narrative={"tagline": "招商银行 · 剩余收益锚 ¥74.72"},
            summary_text="",
            warnings=[],
        ),
        meta=ArtifactMeta(created_at=datetime.now(timezone.utc), source="pipeline:equity_research"),
    )

    enforced = enforce_artifact_contract(art)
    st = enforced.outputs.structured
    assert st["valuation_withheld"] is True
    assert st["thesis"]["price_target"] is None
    assert st["thesis"]["tagline"] is None
    assert enforced.outputs.llm_narrative["tagline"] is None
    assert st["valuation_synthesis"]["valuation_withheld"] is True
    assert st["valuation_synthesis"]["upside_downside"] is None
    assert st["thesis"]["price_target_basis"].startswith("POINT TARGET WITHHELD")
    assert "74.72" not in st["value_investing_review"]["stance_guidance"][0]["valuation_reference"]
    assert "74.4%" not in st["value_investing_review"]["evidence_registry"]["valuation.synthesis"]["value"]
    assert extract_tagline(enforced) is None

    # Even on a legacy persisted row whose thesis.tagline was NOT cleared, extract_tagline refuses target leaks
    legacy = enforced.model_copy(deep=True)
    legacy.outputs.structured["thesis"]["tagline"] = "招商银行 · 目标价 ¥74.72，+74.4%"
    assert extract_tagline(legacy) is None


def test_b4_frontend_recognizes_contract_c1b_clause():
    """B4: Workspace report supplement surfaces [CONTRACT/C1b] withhold disclosures."""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    report_html = (repo_root / "frontend/report.html").read_text(encoding="utf-8")
    report_js = (repo_root / "frontend/assets/report.js").read_text(encoding="utf-8")
    assert 'id="report-contract-notice"' in report_html
    assert r"CONTRACT\/(C\d+[a-z]?)" in report_js
