"""Conservative quote estimate read model for one presented drawing analysis.

The view must never turn a drawing fact into a price.  Until an amount is backed
by approved factory data or an owner-entered quote, the corresponding line is
explicitly marked as missing and carries no numeric amount.
"""

from __future__ import annotations

from typing import Literal, TypedDict

from factory_rfq.domain.model import RequirementSet


class DrawingQuoteLineView(TypedDict):
    key: str
    label: str
    amount_per_piece_cny: float | None
    amount_total_cny: float | None
    source: Literal["knowledge", "estimated", "owner", "missing"]
    note: str | None


class DrawingQuoteEstimateView(TypedDict):
    currency: Literal["CNY"]
    quantity: int | None
    lines: list[DrawingQuoteLineView]
    suggested_min_cny: float | None
    suggested_max_cny: float | None
    margin_note: str | None
    missing_inputs: list[str]
    status: Literal["draft", "ready", "blocked"]


def present_drawing_quote_estimate(
    *,
    requirements: RequirementSet | None,
    quote_blocked: bool,
) -> DrawingQuoteEstimateView:
    """Return the stable snake_case estimate consumed by the owner console."""

    material = requirements.material if requirements is not None else None
    raw_quantity = requirements.quantity if requirements is not None else None
    quantity = raw_quantity if raw_quantity is not None and raw_quantity > 0 else None
    process = requirements.process if requirements is not None else None
    tolerance = requirements.tolerance if requirements is not None else None
    surface_treatment = (
        requirements.surface_treatment if requirements is not None else None
    )

    lines = [
        _missing_line(
            key="material",
            label=f"材料费（{material}）" if material else "材料费",
            note=(
                "缺毛坯重量和审核材料单价"
                if material
                else "缺材料、毛坯重量和审核材料单价"
            ),
        ),
        _missing_line(
            key=_machine_line_key(process),
            label=_machine_line_label(process),
            note="缺机时费率和预计加工工时",
        ),
        _missing_line(
            key="setup",
            label="调机 / 装夹费",
            note="缺审核后的调机费规则",
        ),
    ]
    if surface_treatment:
        lines.append(
            _missing_line(
                key="surface_treatment",
                label=f"表面处理外发费（{surface_treatment}）",
                note="缺审核后的外发单价",
            )
        )
    if tolerance:
        lines.append(
            _missing_line(
                key="inspection",
                label=f"检验费（{tolerance}）",
                note="缺审核后的检验费规则",
            )
        )

    missing_inputs: list[str] = []
    if quantity is None:
        missing_inputs.append("数量")
    if material is None:
        missing_inputs.append("材料确认")
    missing_inputs.extend(("毛坯重量", "材料审核单价"))
    if process is None:
        missing_inputs.append("工艺路线确认")
    missing_inputs.extend(("机时费率确认", "预计加工工时", "调机费规则"))
    if surface_treatment:
        missing_inputs.append(
            "氧化外发价" if _is_anodizing(surface_treatment) else "表面处理外发价"
        )
    if tolerance:
        missing_inputs.append("检验费规则")
    if quote_blocked:
        missing_inputs.append("图纸关键要求复核")
    missing_inputs.append("毛利率与税费口径")

    return {
        "currency": "CNY",
        "quantity": quantity,
        "lines": lines,
        "suggested_min_cny": None,
        "suggested_max_cny": None,
        "margin_note": None,
        "missing_inputs": list(dict.fromkeys(missing_inputs)),
        "status": "blocked",
    }


def _missing_line(
    *,
    key: str,
    label: str,
    note: str,
) -> DrawingQuoteLineView:
    return {
        "key": key,
        "label": label,
        "amount_per_piece_cny": None,
        "amount_total_cny": None,
        "source": "missing",
        "note": note,
    }


def _machine_line_key(process: str | None) -> str:
    normalized = (process or "").lower()
    if "车" in normalized or "turn" in normalized:
        return "machine_turning"
    if "铣" in normalized or "mill" in normalized:
        return "machine_milling"
    return "machine_machining"


def _machine_line_label(process: str | None) -> str:
    key = _machine_line_key(process)
    kind = {
        "machine_turning": "车削机时费",
        "machine_milling": "铣削机时费",
        "machine_machining": "机加工时费",
    }[key]
    return f"{kind}（{process}）" if process else kind


def _is_anodizing(surface_treatment: str) -> bool:
    normalized = surface_treatment.lower()
    return "氧化" in normalized or "anodiz" in normalized
