"""Pivot matrix — 2-D rendering of report_builder."""
from typing import Any, Optional

from core.constants import MAX_EXPORT_ROWS
from core.exceptions import ValidationError
from core.money import HALF_UP, cents_to_float, to_cents

from services._reports_analytics.report_builder import MONEY_METRICS, report_builder


async def pivot_matrix(
    *,
    dim_x: str,
    dim_y: str,
    metric: str,
    period_from: Optional[str] = None,
    period_to: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Pivot 2-D matrix using report_builder under the hood.
    Output: { x_labels: [...], y_labels: [...], cells: [[...]] }.
    `outlet_ids` = cakupan toko pemanggil: None = tidak dibatasi, daftar kosong = hasil kosong (fail-closed; report
    builder sendiri menganggap daftar kosong sebagai "tanpa filter").
    """
    if dim_x == dim_y:
        raise ValidationError("dim_x dan dim_y harus berbeda")
    rows: list[dict[str, Any]] = []
    if outlet_ids is None or outlet_ids:
        rows = (await report_builder(
            dimensions=[dim_y, dim_x],
            metrics=[metric],
            period_from=period_from, period_to=period_to,
            outlet_ids=outlet_ids,
            limit=MAX_EXPORT_ROWS,
        ))["rows"]
    # P3/F7a (ADR-0012): metrik nominal (sales, cogs, …) dijumlah dalam integer sen; metrik hitungan tetap desimal.
    money = metric in MONEY_METRICS
    out = cents_to_float if money else (lambda v: round(v, 2))
    x_labels: list[str] = []
    y_labels: list[str] = []
    matrix: dict[tuple[str, str], Any] = {}
    for r in rows:
        xl = r.get(f"dim_{dim_x}", "(–)")
        yl = r.get(f"dim_{dim_y}", "(–)")
        if xl not in x_labels:
            x_labels.append(xl)
        if yl not in y_labels:
            y_labels.append(yl)
        v = r.get(metric, 0) or 0
        matrix[(yl, xl)] = to_cents(v, rounding=HALF_UP) if money else float(v)
    x_labels.sort()
    y_labels.sort()
    cells: list[list[float]] = []
    row_totals: list[float] = []
    col_totals: dict[str, Any] = {x: 0 for x in x_labels}
    grand: Any = 0
    for yl in y_labels:
        row: list[Any] = []
        rt: Any = 0
        for xl in x_labels:
            v = matrix.get((yl, xl), 0) if money else round(matrix.get((yl, xl), 0.0), 2)
            row.append(v)
            rt += v
            col_totals[xl] = col_totals[xl] + v if money else round(col_totals[xl] + v, 2)
        cells.append([out(v) for v in row])
        row_totals.append(out(rt))
        grand += rt
    return {
        "dim_x": dim_x, "dim_y": dim_y, "metric": metric,
        "x_labels": x_labels, "y_labels": y_labels,
        "cells": cells,
        "row_totals": row_totals,
        "col_totals": [out(col_totals[x]) if money else col_totals[x] for x in x_labels],
        "grand_total": out(grand),
        "filters": {"period_from": period_from, "period_to": period_to, "outlet_ids": outlet_ids},
    }
