"""Resolve audited financial disclosures into existing Phase 7 inputs."""

import json
from collections import defaultdict
from dataclasses import replace
from decimal import localcontext

from app.modules.financial_analysis.inputs import (
    Amount,
    FinancialInputs,
    normalized_amount,
)
from app.modules.financial_analysis.periods import closing_date, fiscal_year
from app.modules.pdf_processing.validation import OCR_ANALYSIS_BLOCKERS


def _composite(method, amounts, *, subtract=False):
    if (
        not amounts
        or any(a is None for a in amounts)
        or len({a.currency for a in amounts}) != 1
    ):
        return None
    if len({a.end_date for a in amounts if a.end_date}) > 1:
        return None
    scopes = {a.evidence().get("scope") for a in amounts} - {None}
    periods = {a.evidence().get("period") for a in amounts} - {None}
    if len(scopes) > 1 or len(periods) > 1:
        return None
    with localcontext() as context:
        context.prec = 48
        value = (
            amounts[0].value - sum(a.value for a in amounts[1:])
            if subtract
            else sum(a.value for a in amounts)
        )
    return Amount(
        value,
        amounts[0].currency,
        next((a.end_date for a in amounts if a.end_date), None),
        method=method,
        components=tuple(amounts),
    )


def resolve_disclosures(data: FinancialInputs, rows) -> FinancialInputs:
    groups = defaultdict(list)
    for row in rows:
        period = fiscal_year(row.reporting_period or "")
        if not period or not row.resolution or row.extraction_method != "pdf_text":
            continue
        if row.validation_status in {
            "invalid",
            "missing",
        } or OCR_ANALYSIS_BLOCKERS.intersection(json.loads(row.warnings or "[]")):
            continue
        value = normalized_amount(row.value, row.currency, row.unit_scale)
        if value is not None:
            end = closing_date(row.period_label)
            if end and (
                end.year != period
                or (
                    str(period) in data.dated_periods
                    and data.dated_periods[str(period)] != end
                )
            ):
                continue
            groups[row.metric_id, str(period)].append(
                Amount(value, row.currency.upper(), end, row)
            )

    for period in sorted({year for _, year in data.values}):

        def supporting(metric, kind=None, *, period=period):
            candidates = [
                a
                for a in groups[metric, period]
                if not kind or a.source.resolution["disclosure_type"] == kind
            ]
            if (
                len(
                    {
                        (a.value, a.currency, a.source.resolution["accounting_basis"])
                        for a in candidates
                    }
                )
                > 1
            ):
                data.rejected.setdefault((metric, period), set()).add(
                    "conflicting_supporting_disclosures"
                )
                return None
            return candidates[0] if candidates else None

        def assign(metric, candidate, *, period=period):
            key = metric, period
            if (
                candidate
                and key not in data.values
                and not any("conflict" in issue for issue in data.rejected.get(key, ()))
            ):
                data.values[key] = replace(candidate, metric=metric)
                data.rejected.pop(key, None)
            elif (
                candidate
                and key in data.values
                and (
                    data.values[key].value != candidate.value
                    or data.values[key].currency != candidate.currency
                )
            ):
                data.resolution_warnings.add("conflicting_support_preserved_primary")

        revenue = data.get("revenue", period)
        gross = supporting("gross_profit", "function_wise_statement")
        direct = data.get("cost_of_revenue", period) or supporting(
            "cost_of_revenue", "function_wise_statement"
        )
        if gross is None and direct and direct.value >= 0:
            gross = _composite(
                "revenue_less_complete_cost_of_sales", [revenue, direct], subtract=True
            )
        assign("gross_profit", gross)
        op = supporting("operating_income", "function_wise_statement")
        expenses = data.get("total_operating_expenses", period) or supporting(
            "total_operating_expenses", "function_wise_statement"
        )
        if op is None and expenses and expenses.value >= 0:
            op = _composite(
                "gross_profit_less_total_operating_expenses",
                [data.get("gross_profit", period), expenses],
                subtract=True,
            )
        pbt, other_income, finance_costs = (
            data.get(metric, period) or supporting(metric, "primary_income_detail")
            for metric in (
                "profit_before_tax",
                "non_operating_other_income",
                "finance_costs",
            )
        )
        bridge_inputs = [pbt, other_income, finance_costs]
        same_statement = (
            all(a and a.source for a in bridge_inputs)
            and len({a.source.source_page for a in bridge_inputs}) == 1
        )
        reported_operating = (
            _composite(
                "reported_pbt_plus_finance_costs_less_separately_reported_other_income_retaining_exceptional_items",
                [
                    _composite("reported_pbt_plus_finance_costs", [pbt, finance_costs]),
                    other_income,
                ],
                subtract=True,
            )
            if same_statement
            else None
        )
        if (
            op
            and reported_operating
            and (op.value, op.currency)
            != (reported_operating.value, reported_operating.currency)
        ):
            data.resolution_warnings.add("reported_operating_profit_bridge_mismatch")
            reported_operating = None
        management = supporting("operating_income", "management_review")
        if not (op or management or data.get("operating_income", period)):
            # The operating boundary must be established independently.
            reported_operating = None
        assign(
            "operating_income",
            op or management,
        )
        assign(
            "operating_income",
            reported_operating if not data.get("operating_income", period) else None,
        )
        if reported_operating:
            data.supporting_evidence[f"reported_operating_profit:{period}"] = (
                reported_operating.evidence()
            )
        primary_op = data.get("operating_income", period)
        if primary_op and primary_op.evidence()["accounting_basis"] == "reported":
            assign("reported_operating_income", primary_op)
        elif op or reported_operating:
            assign("reported_operating_income", op or reported_operating)
        assign("ebitda", supporting("ebitda", "function_wise_statement"))
        depreciation = data.get("depreciation_amortization", period) or supporting(
            "depreciation_amortization", "primary_income_detail"
        )
        if depreciation and depreciation.value >= 0 and not data.get("ebitda", period):
            reported_ebit = data.get("ebit", period) or reported_operating
            assign(
                "ebitda",
                _composite(
                    "reported_ebit_plus_depreciation_amortization",
                    [reported_ebit, depreciation],
                ),
            )

        def aggregate(metric, stem, *, period=period, supporting=supporting):
            total = supporting(metric)
            pieces = [
                supporting(f"{side}_{stem}") for side in ("current", "non_current")
            ]
            subtotal = _composite("sum_current_and_non_current", pieces)
            if (
                total
                and subtotal
                and (total.value, total.currency) != (subtotal.value, subtotal.currency)
            ):
                data.rejected.setdefault((metric, period), set()).add(
                    "conflicting_supporting_disclosures"
                )
                return None
            if "conflicting_supporting_disclosures" in data.rejected.get(
                (metric, period), ()
            ):
                return None
            return total or subtotal

        borrowings = aggregate("total_borrowings", "borrowings")
        leases = aggregate("total_lease_liabilities", "lease_liabilities")
        carrying_leases = supporting(
            "total_lease_liabilities", "financial_instruments_carrying_value"
        )
        if carrying_leases:
            data.supporting_evidence[f"lease_carrying_value:{period}"] = (
                carrying_leases.evidence()
            )
        other_liabilities = supporting("other_financial_liabilities_carrying_value")
        if other_liabilities:
            data.supporting_evidence[f"other_financial_liabilities:{period}"] = (
                other_liabilities.evidence()
            )
        if any(amount and amount.value < 0 for amount in (borrowings, leases)):
            borrowings = leases = None
        assign("total_debt", supporting("total_debt"))
        assign(
            "total_debt",
            _composite(
                "lease_inclusive_debt_borrowings_plus_lease_carrying_amount",
                [borrowings, leases],
            ),
        )
        if leases and not data.get("total_debt", period):
            data.rejected.setdefault(("total_debt", period), set()).add(
                "lease_total_verified_borrowings_incomplete"
            )
            data.supporting_evidence[f"lease_liabilities:{period}"] = leases.evidence()
        separate_liability = supporting("convertible_preference_share_liability")
        if separate_liability:
            data.supporting_evidence[
                f"convertible_preference_share_liability:{period}"
            ] = separate_liability.evidence()

        facility = supporting("total_funded_facility_borrowings")
        if facility and (
            not borrowings
            or borrowings.value != facility.value
            or borrowings.currency != facility.currency
        ):
            data.rejected.setdefault(("scoring_total_debt", period), set()).add(
                "funded_facility_balance_requires_reconciliation"
            )
        if facility:
            data.supporting_evidence[f"funded_facility_borrowings:{period}"] = (
                facility.evidence()
            )
        if "conflicting_supporting_disclosures" in data.issues(
            "total_funded_facility_borrowings", period
        ):
            data.rejected.setdefault(("scoring_total_debt", period), set()).add(
                "funded_facility_balance_requires_reconciliation"
            )
        debt = data.get("total_debt", period)
        hybrid = supporting("cash_redeemable_hybrid_excluded_from_borrowings")
        terms = supporting("mandatory_equity_settled_hybrid")
        # A published lease-inclusive debt aggregate is only sufficient for V2
        # when separately disclosed hybrids have been accounted for.
        if separate_liability and separate_liability.value > 0:
            if hybrid and terms:
                data.rejected.setdefault(("scoring_total_debt", period), set()).add(
                    "conflicting_hybrid_settlement_terms"
                )
            elif (
                hybrid
                and (hybrid.value, hybrid.currency)
                == (separate_liability.value, separate_liability.currency)
                and borrowings
                and leases
            ):
                debt = _composite(
                    "funded_borrowings_plus_leases_plus_separate_cash_redeemable_hybrid",
                    [borrowings, leases, hybrid],
                )
                if debt:
                    data.supporting_evidence[f"hybrid_treatment:{period}"] = (
                        hybrid.evidence()
                    )
            elif not terms or (terms.value, terms.currency) != (
                separate_liability.value,
                separate_liability.currency,
            ):
                data.rejected.setdefault(("scoring_total_debt", period), set()).add(
                    "hybrid_cash_settlement_unresolved"
                )
            else:
                data.supporting_evidence[f"hybrid_treatment:{period}"] = (
                    terms.evidence()
                )
        if not debt:
            data.rejected.setdefault(("scoring_total_debt", period), set()).update(
                data.issues("total_debt", period)
            )
        if debt and not data.rejected.get(("scoring_total_debt", period)):
            assign("scoring_total_debt", debt)
        for metric in ("payment_default", "inability_to_meet_current_obligations"):
            event = supporting(metric, "verified_financial_distress")
            if event:
                assign(metric, event)

        assign("interest_expense", supporting("interest_expense", "finance_cost_note"))
        amounts = [
            supporting(metric, "finance_cost_note")
            for metric in ("lease_interest", "borrowing_interest")
        ]
        tax_interest = supporting("tax_interest", "finance_cost_note")
        interest_with_tax = _composite(
            "finance_cost_note_bridge",
            [*amounts, *([tax_interest] if tax_interest else [])],
        )
        finance_costs_match = not finance_costs or (
            interest_with_tax
            and (finance_costs.value, finance_costs.currency)
            == (interest_with_tax.value, interest_with_tax.currency)
        )
        # An omitted borrowing-interest line is insufficient. A published zero is valid.
        if (
            all(a is not None and a.value >= 0 for a in amounts)
            and not groups["unclassified_interest", period]
            and finance_costs_match
        ):
            assign(
                "interest_expense",
                _composite(
                    "lease_and_borrowing_interest_excluding_tax_interest", amounts
                ),
            )
        if data.get("interest_expense", period) and not data.get("ebit", period):
            assign("ebit", reported_operating)
        if amounts[0] and not data.get("interest_expense", period):
            data.rejected.setdefault(("interest_expense", period), set()).add(
                "interest_components_incomplete_or_unclassified"
            )
            data.supporting_evidence[f"lease_interest:{period}"] = amounts[0].evidence()
            for metric in ("tax_interest", "unclassified_interest"):
                component = supporting(metric, "finance_cost_note")
                if component:
                    data.supporting_evidence[f"{metric}:{period}"] = (
                        component.evidence()
                    )

        assign("eligible_liquid_investments", supporting("eligible_liquid_investments"))
        eligible_funds = supporting("eligible_liquid_funds")
        if eligible_funds:
            data.supporting_evidence[f"eligible_liquid_fund_component:{period}"] = (
                eligible_funds.evidence()
            )
        disclosed_funds = supporting(
            "current_liquid_funds_unverified_availability"
        ) or supporting("quoted_current_funds")
        if not data.get("eligible_liquid_investments", period) and disclosed_funds:
            data.rejected.setdefault(
                ("eligible_liquid_investments", period), set()
            ).add("investment_eligibility_or_restrictions_unresolved")
            data.supporting_evidence[f"current_funds:{period}"] = (
                disclosed_funds.evidence()
            )

        if not data.get("gross_profit", period):
            data.rejected.setdefault(("gross_profit", period), set()).add(
                "gross_profit_or_complete_direct_costs_not_disclosed_as_resolved"
            )
    return data
