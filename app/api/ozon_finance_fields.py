from datetime import date


SERVICE_RECALCULATION_START = date(2026, 12, 1)


def uses_legacy_discount_points(accrual_date):
    """Interpret bonus by the accrual day used by Ozon's financial report."""
    try:
        accrual_day = date.fromisoformat(str(accrual_date))
    except ValueError:
        # Compatibility for callers parsing an undated response.
        return True
    return accrual_day < SERVICE_RECALCULATION_START
