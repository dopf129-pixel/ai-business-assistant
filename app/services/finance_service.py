from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from api.ozon_client import OzonClient
from api.ozon_finance_fields import uses_legacy_discount_points


class FinanceService:

    def __init__(self):

        self.ozon = OzonClient()
        self.accrual_types = {}
        self._daily_accrual_cache = {}

    def begin_read_session(self):

        self._daily_accrual_cache = {}


    def to_decimal(
        self,
        value
    ):

        try:
            return Decimal(
                str(value or "0")
            )
        except (
            InvalidOperation,
            TypeError,
            ValueError
        ):
            return Decimal("0")

    def load_accrual_types(self):

        response = (
            self.ozon
            .get_accrual_types()
        )

        if response.get("error"):

            return response

        self.accrual_types = {
            int(item.get("id")): {
                "name": item.get("name"),
                "description": item.get(
                    "description"
                )
            }
            for item in response.get(
                "accrual_types",
                []
            )
            if item.get("id") is not None
        }

        return {
            "error": False,
            "count": len(
                self.accrual_types
            )
        }

    def get_type_description(
        self,
        type_id
    ):

        try:
            type_id = int(type_id)
        except (
            TypeError,
            ValueError
        ):
            return "Неизвестный тип"

        type_info = (
            self.accrual_types
            .get(type_id)
        )

        if not type_info:
            return f"Тип {type_id}"

        return (
            type_info.get(
                "description"
            )
            or type_info.get(
                "name"
            )
            or f"Тип {type_id}"
        )

    def get_daily_account_finance(
        self,
        accrual_date
    ):

        return self.get_daily_finance(
            accrual_date,
            sku=None
        )

    def get_period_posting_numbers(self, date_from, date_to):
        """Collect unique posting numbers from the already-read daily accruals.

        The experimental economics report uses these identifiers to ask the
        replacement accrual-postings endpoint for per-type amounts. Daily
        responses are normally in this service's request-local cache, so this
        does not add another by-day request after the period summary.
        """
        try:
            start = date.fromisoformat(str(date_from))
            end = date.fromisoformat(str(date_to))
        except (TypeError, ValueError):
            return {
                "error": True,
                "code": "OZON_FINANCE_POSTING_DATE_RANGE_INVALID",
            }
        if end < start:
            return {
                "error": True,
                "code": "OZON_FINANCE_POSTING_DATE_RANGE_INVALID",
            }

        posting_numbers = set()
        current = start
        while current <= end:
            response = self._get_accruals_by_day(current.isoformat())
            if not isinstance(response, dict) or response.get("error") is True:
                return {
                    "error": True,
                    "code": "OZON_FINANCE_POSTING_NUMBERS_UNAVAILABLE",
                }
            accruals = response.get("accruals")
            if not isinstance(accruals, list):
                return {
                    "error": True,
                    "code": "OZON_FINANCE_POSTING_NUMBERS_INVALID",
                }
            for accrual in accruals:
                if not isinstance(accrual, dict):
                    return {
                        "error": True,
                        "code": "OZON_FINANCE_POSTING_NUMBERS_INVALID",
                    }
                if accrual.get("accrued_category") != "POSTING":
                    continue
                posting_number = str(accrual.get("unit_number") or "").strip()
                if not posting_number:
                    return {
                        "error": True,
                        "code": "OZON_FINANCE_POSTING_NUMBERS_INVALID",
                    }
                posting_numbers.add(posting_number)
            current += timedelta(days=1)

        return {
            "error": False,
            "posting_numbers": sorted(posting_numbers),
            "posting_count": len(posting_numbers),
        }


    def get_daily_finance(
        self,
        accrual_date,
        sku=None
    ):

        if not self.accrual_types:

            load_result = (
                self.load_accrual_types()
            )

            if load_result.get("error"):
                return load_result

        response = self._get_accruals_by_day(
            accrual_date
        )

        if response.get("error"):

            return response

        result = {
            "error": False,
            "date": str(
                accrual_date
            ),
            "sku": (
                str(sku)
                if sku is not None
                else None
            ),
            "operations": 0,
            "sales_count": 0,
            "gross_sales": Decimal("0"),
            "discount_points": Decimal("0"),
            "net_accrual": Decimal("0"),
            "commission": Decimal("0"),
            "logistics": Decimal("0"),
            "acquiring": Decimal("0"),
            "other_fees": Decimal("0"),
            "fee_breakdown": {},
            "accrual_type_breakdown": {},
        }

        count_discount_points = uses_legacy_discount_points(accrual_date)
        for accrual in response.get(
            "accruals",
            []
        ):

            if not self._matches_sku(
                accrual,
                sku
            ):
                continue

            result["operations"] += 1

            total_amount = (
                self.to_decimal(
                    accrual
                    .get(
                        "total_amount",
                        {}
                    )
                    .get("amount")
                )
            )

            result["net_accrual"] += (
                total_amount
            )

            category = accrual.get(
                "accrued_category"
            )

            if category == "POSTING":

                self._process_posting(
                    accrual,
                    sku,
                    result,
                    count_discount_points=count_discount_points,
                )

            self._process_item_fees(
                accrual,
                sku,
                result
            )
            if sku is None:
                self._process_fee_nodes(
                    accrual.get("non_item_fee"),
                    result,
                )
                self._process_fee_nodes(
                    accrual.get("container_fees"),
                    result,
                )

        result["other_fees"] = (
            result["net_accrual"]
            - result["gross_sales"]
            - result["commission"]
            - result["logistics"]
            - result["acquiring"]
        )

        return self._serialize_result(
            result
        )

    def get_daily_sale_posting_evidence(
        self,
        accrual_date
    ):

        response = self._get_accruals_by_day(
            accrual_date
        )

        if (
            not isinstance(response, dict)
            or response.get("error") is True
        ):
            return {
                "error": True,
                "code": (
                    "FINANCE_SALE_POSTING_EVIDENCE_UNAVAILABLE"
                ),
                "date": str(accrual_date),
                "complete": False,
                "records": [],
            }

        accruals = response.get(
            "accruals"
        )
        if not isinstance(
            accruals,
            list
        ):
            return {
                "error": True,
                "code": (
                    "FINANCE_SALE_POSTING_EVIDENCE_INVALID"
                ),
                "date": str(accrual_date),
                "complete": False,
                "records": [],
            }

        records = []
        malformed_sale_records = 0

        for accrual in accruals:

            if not isinstance(
                accrual,
                dict
            ):
                malformed_sale_records += 1
                continue

            if accrual.get(
                "accrued_category"
            ) != "POSTING":
                continue

            posting = accrual.get(
                "posting"
            )
            if posting is None:
                continue

            if not isinstance(
                posting,
                dict
            ):
                malformed_sale_records += 1
                continue

            products = posting.get(
                "products"
            )
            if products is None:
                continue

            if not isinstance(
                products,
                list
            ):
                malformed_sale_records += 1
                continue

            posting_number = str(
                accrual.get(
                    "unit_number"
                )
                or ""
            ).strip()

            for product in products:

                if not isinstance(
                    product,
                    dict
                ):
                    malformed_sale_records += 1
                    continue

                commission = product.get(
                    "commission"
                )
                if commission is None:
                    continue

                if not isinstance(
                    commission,
                    dict
                ):
                    malformed_sale_records += 1
                    continue

                sale_amount = commission.get(
                    "sale_amount"
                )
                if sale_amount is None:
                    continue

                if not isinstance(
                    sale_amount,
                    dict
                ):
                    malformed_sale_records += 1
                    continue

                raw_amount = sale_amount.get(
                    "amount"
                )
                if raw_amount is None:
                    continue

                try:
                    amount = Decimal(
                        str(raw_amount)
                    )
                except (
                    InvalidOperation,
                    TypeError,
                    ValueError
                ):
                    malformed_sale_records += 1
                    continue

                if not amount.is_finite():
                    malformed_sale_records += 1
                    continue

                if amount <= Decimal("0"):
                    continue

                sku = str(
                    product.get("sku")
                    or ""
                ).strip()

                if (
                    not posting_number
                    or not sku
                ):
                    malformed_sale_records += 1
                    continue

                records.append({
                    "posting_number": posting_number,
                    "sku": sku,
                    "accrual_date": str(
                        accrual_date
                    ),
                    "source": (
                        "OZON_FINANCE_ACCRUAL_BY_DAY"
                    ),
                })

        return {
            "error": False,
            "status": (
                "FINANCE_SALE_POSTING_EVIDENCE_READY"
                if malformed_sale_records == 0
                else "FINANCE_SALE_POSTING_EVIDENCE_PARTIAL"
            ),
            "date": str(accrual_date),
            "complete": (
                malformed_sale_records == 0
            ),
            "record_count": len(records),
            "malformed_sale_record_count": (
                malformed_sale_records
            ),
            "records": records,
        }


    def get_daily_discount_points_evidence(self, accrual_date, sku):
        """Return exact-SKU positive sale rows with evidence of legacy points.

        This deliberately does not reuse the financial summary: that aggregate
        initializes discount points at zero and cannot distinguish an explicit
        zero bonus from a missing bonus field.
        """
        target_sku = str(sku or "").strip()
        response = self._get_accruals_by_day(accrual_date)
        empty = {
            "error": True,
            "status": "FINANCE_DISCOUNT_POINTS_EVIDENCE_UNAVAILABLE",
            "date": str(accrual_date),
            "complete": False,
            "record_count": 0,
            "records": [],
        }
        if not target_sku:
            return {**empty, "status": "FINANCE_DISCOUNT_POINTS_SKU_REQUIRED"}
        if not isinstance(response, dict) or response.get("error") is True:
            return empty
        accruals = response.get("accruals")
        pages_loaded = response.get("pages_loaded")
        if (
            not isinstance(accruals, list)
            or not isinstance(pages_loaded, int)
            or isinstance(pages_loaded, bool)
            or pages_loaded < 1
            or response.get("last_id") not in (None, "")
        ):
            return {
                **empty,
                "status": "FINANCE_DISCOUNT_POINTS_EVIDENCE_PARTIAL",
            }

        count_discount_points = uses_legacy_discount_points(accrual_date)
        records_by_identity = {}
        malformed = 0
        conflicts = 0
        for accrual in accruals:
            if not isinstance(accrual, dict):
                malformed += 1
                continue
            if accrual.get("accrued_category") != "POSTING":
                continue
            posting = accrual.get("posting")
            if not isinstance(posting, dict):
                malformed += 1
                continue
            products = posting.get("products")
            if not isinstance(products, list):
                malformed += 1
                continue
            posting_number = str(accrual.get("unit_number") or "").strip()
            for product in products:
                if not isinstance(product, dict):
                    malformed += 1
                    continue
                product_sku = str(product.get("sku") or "").strip()
                if not product_sku:
                    # An unresolved product cannot be safely excluded as a
                    # different SKU when asserting a complete SKU cohort.
                    malformed += 1
                    continue
                if product_sku != target_sku:
                    continue
                if not posting_number:
                    malformed += 1
                    continue
                commission = product.get("commission")
                sale_amount = (
                    commission.get("sale_amount")
                    if isinstance(commission, dict)
                    else None
                )
                raw_sale = (
                    sale_amount.get("amount")
                    if isinstance(sale_amount, dict)
                    else None
                )
                try:
                    sale = Decimal(str(raw_sale))
                except (InvalidOperation, TypeError, ValueError):
                    malformed += 1
                    continue
                if not sale.is_finite():
                    malformed += 1
                    continue
                if sale <= Decimal("0"):
                    # Cancellation/reversal rows are not part of the successful-sale cohort.
                    continue
                bonus = commission.get("bonus") if isinstance(commission, dict) else None
                raw_bonus = bonus.get("amount") if isinstance(bonus, dict) else None
                if not count_discount_points:
                    raw_bonus = 0
                try:
                    points = Decimal(str(raw_bonus))
                except (InvalidOperation, TypeError, ValueError):
                    malformed += 1
                    continue
                if (
                    not points.is_finite()
                    or points < Decimal("0")
                    or points > sale
                ):
                    malformed += 1
                    continue
                key = (posting_number, target_sku)
                value = (sale, points)
                previous = records_by_identity.get(key)
                if previous is None:
                    records_by_identity[key] = value
                elif previous != value:
                    conflicts += 1

        complete = malformed == 0 and conflicts == 0
        return {
            "error": False,
            "status": (
                "FINANCE_DISCOUNT_POINTS_EVIDENCE_READY"
                if complete
                else "FINANCE_DISCOUNT_POINTS_EVIDENCE_PARTIAL"
            ),
            "date": str(accrual_date),
            "complete": complete,
            "record_count": len(records_by_identity),
            "malformed_record_count": malformed,
            "conflicting_duplicate_count": conflicts,
            "records": [
                {
                    "posting_number": posting_number,
                    "sku": target_sku,
                    "sale_amount": str(sale),
                    "discount_points": str(points),
                }
                for (posting_number, _), (sale, points)
                in sorted(records_by_identity.items())
            ],
        }


    def _get_accruals_by_day(
        self,
        accrual_date
    ):

        cache_key = str(
            accrual_date
        )

        if (
            cache_key
            in self._daily_accrual_cache
        ):
            return (
                self._daily_accrual_cache[
                    cache_key
                ]
            )

        response = (
            self.ozon
            .get_accruals_by_day(
                accrual_date
            )
        )

        if (
            isinstance(
                response,
                dict
            )
            and response.get(
                "error"
            ) is not True
        ):
            self._daily_accrual_cache[
                cache_key
            ] = response

        return response


    def _matches_sku(
        self,
        accrual,
        sku
    ):

        if sku is None:
            return True

        target_sku = str(sku)

        posting = accrual.get(
            "posting"
        ) or {}

        for product in posting.get(
            "products",
            []
        ):

            if str(
                product.get("sku")
            ) == target_sku:
                return True

        item_fees = accrual.get(
            "item_fees"
        ) or {}

        for item in item_fees.get(
            "fees",
            []
        ):

            if str(
                item.get("sku")
            ) == target_sku:
                return True

        return False

    def _process_posting(
        self,
        accrual,
        sku,
        result,
        *,
        count_discount_points,
    ):

        posting = accrual.get(
            "posting"
        ) or {}

        target_sku = (
            str(sku)
            if sku is not None
            else None
        )

        for product in posting.get(
            "products",
            []
        ):

            product_sku = str(
                product.get("sku")
            )

            if (
                target_sku is not None
                and product_sku
                != target_sku
            ):
                continue

            commission_data = (
                product.get(
                    "commission"
                )
                or {}
            )

            sale_amount = (
                self.to_decimal(
                    commission_data
                    .get(
                        "sale_amount",
                        {}
                    )
                    .get("amount")
                )
            )

            sale_commission = (
                self.to_decimal(
                    commission_data
                    .get(
                        "sale_commission",
                        {}
                    )
                    .get("amount")
                )
            )

            bonus = commission_data.get("bonus")
            if count_discount_points and bonus is not None:
                bonus_amount = self._money_amount(bonus)
                if bonus_amount is None:
                    result["_discount_points_invalid"] = True
                else:
                    result["discount_points"] += bonus_amount

            if sale_amount > Decimal("0"):
                result["sales_count"] += 1
            result["gross_sales"] += (
                sale_amount
            )
            result["commission"] += (
                sale_commission
            )

            delivery = (
                product.get(
                    "delivery"
                )
                or {}
            )

            for service in delivery.get(
                "services",
                []
            ):

                self._add_fee(
                    result,
                    service.get("type_id"),
                    self.to_decimal(
                        service
                        .get(
                            "accrued",
                            {}
                        )
                        .get("amount")
                    )
                )

    def _process_item_fees(
        self,
        accrual,
        sku,
        result
    ):

        item_fees = accrual.get(
            "item_fees"
        ) or {}

        target_sku = (
            str(sku)
            if sku is not None
            else None
        )

        for item in item_fees.get(
            "fees",
            []
        ):

            item_sku = str(
                item.get("sku")
            )

            if (
                target_sku is not None
                and item_sku
                != target_sku
            ):
                continue

            for fee in item.get(
                "fees",
                []
            ):

                self._add_fee(
                    result,
                    fee.get("type_id"),
                    self.to_decimal(
                        fee
                        .get(
                            "accrued",
                            {}
                        )
                        .get("amount")
                    )
                )

    def _process_fee_nodes(
        self,
        node,
        result,
    ):

        """Collect fee detail from seller-level and container accrual nodes.

        The daily accrual response contains fee leaves in more than one place.
        This records their type breakdown for reports without changing the
        account totals, which continue to come from ``total_amount``.
        """

        if isinstance(node, list):
            for item in node:
                self._process_fee_nodes(item, result)
            return

        if not isinstance(node, dict):
            return

        accrued = node.get("accrued")
        type_id = node.get("type_id")
        if type_id is not None and isinstance(accrued, dict):
            self._add_fee(
                result,
                type_id,
                self.to_decimal(accrued.get("amount")),
            )
            return

        for value in node.values():
            self._process_fee_nodes(value, result)

    def _add_fee(
        self,
        result,
        type_id,
        amount
    ):

        description = (
            self.get_type_description(
                type_id
            )
        )

        self._add_accrual_type(
            result,
            type_id,
            amount,
        )

        result["fee_breakdown"][
            description
        ] = (
            result["fee_breakdown"]
            .get(
                description,
                Decimal("0")
            )
            + amount
        )

        try:
            type_id = int(type_id)
        except (
            TypeError,
            ValueError
        ):
            return

        if type_id == 1:

            result["acquiring"] += (
                amount
            )

        elif type_id in (
            29,
            32,
            98
        ):

            result["logistics"] += (
                amount
            )

        elif type_id == 69:

            result["commission"] += (
                amount
            )

    def _add_accrual_type(
        self,
        result,
        type_id,
        amount,
    ):
        try:
            type_id = int(type_id)
        except (TypeError, ValueError):
            return

        type_info = self.accrual_types.get(type_id) or {}
        key = str(type_id)
        entry = result["accrual_type_breakdown"].setdefault(
            key,
            {
                "name": type_info.get("name"),
                "description": type_info.get("description"),
                "amount": Decimal("0"),
            },
        )
        entry["amount"] += amount

    def _serialize_result(
        self,
        result
    ):

        if result.pop("_discount_points_invalid", False):
            return {
                "error": True,
                "code": "FINANCE_DISCOUNT_POINTS_INVALID",
                "date": result.get("date"),
            }

        decimal_fields = (
            "gross_sales",
            "discount_points",
            "net_accrual",
            "commission",
            "logistics",
            "acquiring",
            "other_fees"
        )

        for field in decimal_fields:

            result[field] = float(
                result[field]
                .quantize(
                    Decimal("0.01")
                )
            )

        result["fee_breakdown"] = {
            key: float(
                value.quantize(
                    Decimal("0.01")
                )
            )
            for key, value
            in result[
                "fee_breakdown"
            ].items()
        }

        result["accrual_type_breakdown"] = {
            key: {
                "name": value.get("name"),
                "description": value.get("description"),
                "amount": float(
                    value["amount"].quantize(
                        Decimal("0.01")
                    )
                ),
            }
            for key, value in result[
                "accrual_type_breakdown"
            ].items()
        }

        return result

    @staticmethod
    def _money_amount(money):
        if not isinstance(money, dict) or money.get("amount") is None:
            return None
        try:
            amount = Decimal(str(money["amount"]))
        except (InvalidOperation, TypeError, ValueError):
            return None
        return amount if amount.is_finite() else None
