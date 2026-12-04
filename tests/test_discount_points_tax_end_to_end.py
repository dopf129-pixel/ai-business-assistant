from api.ozon_client import OzonClient
from api.period_profit_runtime_ozon_client import PeriodProfitRuntimeOzonClient
from period_profit_compact_response import compact_period_profit_result
from period_profit_response import build_period_profit_response
from services.finance_service import FinanceService
from services.period_profit_summary_service import PeriodProfitSummaryService
from services.period_profit_tax_policy_summary_service import (
    PeriodProfitTaxPolicySummaryService,
)
from services.tax_service import TaxService


def _money(amount):
    return {"amount": str(amount), "currency": "RUB"}


def _finance_service():
    finance = FinanceService.__new__(FinanceService)
    finance.accrual_types = {1: {"name": "fixture", "description": "fixture"}}
    finance._daily_accrual_cache = {}
    finance._get_accruals_by_day = lambda _day: {
        "error": False,
        "pages_loaded": 1,
        "accruals": [
            {
                "accrued_category": "POSTING",
                "unit_number": "example-posting",
                "total_amount": _money(800),
                "posting": {
                    "products": [
                        {
                            "sku": "SKU-1",
                            "commission": {
                                "sale_amount": _money(1000),
                                "sale_price": _money(900),
                                "bonus": _money(100),
                                "sale_commission": _money(0),
                            },
                        },
                    ],
                },
            },
        ],
    }
    return finance


def _summary(selected=False, *, day="2026-08-01"):
    finance = _finance_service()
    base = PeriodProfitSummaryService(
        finance,
        cost_service=None,
        tax_rate=0.0,
    )
    tax = PeriodProfitTaxPolicySummaryService(
        base,
        TaxService(),
        {
            "error": False,
            "configured": True,
            "policy": {
                "mode": "USN_INCOME",
                "tax_rate": 6.0,
                "minimum_tax_rate": 1.0,
            },
        },
    )
    product = {
        "product_id": "product-1",
        "offer_id": "offer-1",
        "sku": "SKU-1",
        "cost": 300.0,
    }
    if selected:
        product["_period_profit_selected_scope"] = True
    return tax.calculate(
        day,
        day,
        [product],
    )


def test_all_products_finance_to_telegram_uses_discount_adjusted_tax():
    summary = _summary()

    assert summary["error"] is False
    assert summary["revenue"] == 1000.0
    assert summary["discount_points"] == 100.0
    assert summary["revenue_tax_base"] == 900.0
    assert summary["tax"] == 54.0
    assert summary["profit"] == 446.0

    response = build_period_profit_response(summary)
    compact = compact_period_profit_result({
        "error": False,
        "status": "PERIOD_PROFIT_QUERY_READY",
        "summary": summary,
        "text": response["text"],
    })

    assert "Баллы за скидки: 100.00 ₽" in response["text"]
    assert "Выручка для расчёта налога: 900.00 ₽ (90.00%)" in response["text"]
    assert "Налог: 54.00 ₽ (5.40%)" in response["text"]
    assert "Баллы за скидки: 100.00 ₽" in compact["text"]
    assert "Выручка для расчёта налога: 900.00 ₽" in compact["text"]
    assert "Налог: 54.00 ₽" in compact["text"]


def test_selected_products_finance_keeps_points_without_account_fallback():
    summary = _summary(selected=True)

    assert summary["error"] is False
    assert summary["account_level_ozon_accruals_included"] is False
    assert summary["discount_points"] == 100.0
    assert summary["revenue_tax_base"] == 900.0
    assert summary["tax"] == 54.0



def test_december_recalculation_does_not_reduce_tax_base_or_change_ozon_net():
    november = _summary(day="2026-11-30")
    december = _summary(day="2026-12-01")

    assert november["discount_points"] == 100
    assert november["tax"] == 54
    assert december["error"] is False
    assert december["revenue"] == 1000
    assert december["discount_points"] == 0
    assert december["revenue_tax_base"] == 1000
    assert december["net_accrual"] == november["net_accrual"] == 800
    assert december["tax"] == 60
    assert december["profit"] == 440


def test_post_cutover_recalculation_is_not_discount_points_evidence():
    finance = _finance_service()
    november = finance.get_daily_discount_points_evidence("2026-11-30", "SKU-1")
    december = finance.get_daily_discount_points_evidence("2026-12-01", "SKU-1")

    assert november["complete"] is True
    assert november["records"][0]["discount_points"] == "100"
    assert december["complete"] is True
    assert december["records"][0]["discount_points"] == "0"


def test_recover_december_revenue_from_sale_and_partner_payment(monkeypatch):
    def get_page(_client, _endpoint, _data, **_options):
        return {
            "accruals": [{
                "accrued_category": "POSTING",
                "total_amount": _money("78.85"),
                "posting": {
                    "products": [{
                        "sku": "SKU-1",
                        "commission": {
                            "sale_price": _money("73.16"),
                            "coinvestment": _money("0.73"),
                            "bonus": _money("5.96"),
                            "sale_commission": _money("-1.00"),
                        },
                    }],
                },
            }],
        }

    monkeypatch.setattr(OzonClient, "_post", get_page)
    finance = _finance_service()
    del finance._get_accruals_by_day
    finance.ozon = PeriodProfitRuntimeOzonClient()

    november = finance.get_daily_finance("2026-11-30")
    december = finance.get_daily_finance("2026-12-01", sku="SKU-1")

    assert november["gross_sales"] == 79.85
    assert november["discount_points"] == 5.96
    assert december["gross_sales"] == 73.89
    assert december["discount_points"] == 0
    assert december["commission"] == -1
    assert december["other_fees"] == 5.96
    assert december["net_accrual"] == 78.85
