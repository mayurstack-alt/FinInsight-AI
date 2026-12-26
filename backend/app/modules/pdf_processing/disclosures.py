"""Targeted native reads of comparable annual financial disclosures."""

import io
import re
from collections import Counter
from decimal import Decimal

import pdfplumber

from app.modules.pdf_processing.models import (
    ExtractionMethod,
    FinancialValue,
    PageText,
    StatementScope,
    StatementType,
)
from app.modules.pdf_processing.normalization import (
    _currency_and_symbol,
    _unit_scale,
    normalize_metric_label,
    parse_financial_number,
)

_SCOPE = re.compile(r"\b(consolidated|standalone)\b", re.IGNORECASE)
_YEARS = re.compile(r"\b(20\d{2})\b")
_MONTH_DAY = r"(?:\d{1,2}\s+[A-Za-z]{3,9}|[A-Za-z]{3,9}\s+\d{1,2}),?"
_CURRENT_INVESTMENTS = r"(?:investments\s*[–-]\s*current|^current investments$)"
_UNIT_CAPTION = re.compile(
    r"\((?:in\s+)?[^()]{0,22}\b(?:crores?|lakhs?|lacs?|millions?|billions?|thousands?)\b[^()]{0,90}\)",
    re.IGNORECASE,
)
_NUMBER = r"\(?[-−]?\d[\d,]*(?:\.\d+)?\)?|[-–—]"
_PAIR = re.compile(rf"^(.*?)\s+({_NUMBER})\s+({_NUMBER})$")
_TITLE = re.compile(
    r"function[- ]wise classification|overview of the (?:consolidated|standalone) financial results"
    r"|finance costs? consists? of|changes in lease liabilities|investments\s*[–-]\s*current|liquid mutual fund units"
    r"|(?:consolidated|standalone) (?:balance sheet|statement of profit and loss)|no outstanding borrowings"
    r"|total funded borrowings outstanding under (?:bank|credit) facilities|defaulted on (?:its )?(?:debt|loan) payments|was unable to meet its current financial obligations"
    r"|carrying value of financial instruments by categories|preference shares\s+(?:redeemable in cash|mandatorily settled in equity)",
    re.IGNORECASE,
)
_LIABILITIES = re.compile(
    r"^(?:total )?(non\s*[-–]?\s*current|current) liabilities$", re.IGNORECASE
)
_DATED_DISCLOSURES = {
    "total_funded_facility_borrowings": r"total funded borrowings outstanding under (?:bank|credit) facilities (?:were|was)",
    "payment_default": r"(?:the group|the company) (?:had )?defaulted on (?:its )?(?:debt|loan) payments",
    "inability_to_meet_current_obligations": r"(?:the group|the company) was unable to meet its current financial obligations",
    "mandatory_equity_settled_hybrid": r"the carrying amount of preference shares mandatorily settled in equity (?:was|were)",
    "cash_redeemable_hybrid_excluded_from_borrowings": r"the carrying amount of preference shares redeemable in cash and excluded from (?:total )?borrowings (?:was|were)",
}
_COMPONENTS = {
    "interest on lease liabilities": "lease_interest",
    "interest on borrowings": "borrowing_interest",
    "interest on loans and borrowings": "borrowing_interest",
    "interest expense on borrowings and lease liabilities": "interest_expense",
    "interest on tax matters": "tax_interest",
    "other interest costs": "unclassified_interest",
    "balance at the end of the year": "total_lease_liabilities",
    "mutual fund units quoted": "quoted_current_funds",
    "government bonds and securities quoted": "quoted_current_government_securities",
    "liquid mutual fund units": "current_liquid_funds_unverified_availability",
}
_INVESTMENT_COMPONENTS = {
    "unrestricted daily redeemable money market funds excluding cash equivalents",
    "unrestricted daily redeemable liquid mutual funds excluding cash equivalents",
}
_TARGETS = {
    "management_review": {"operating_income"},
    "function_wise_statement": {"operating_income", "gross_profit", "ebitda"},
    "finance_cost_note": {"interest_expense", "ebitda"},
    "lease_note": {"total_debt"},
    "investment_note": {"eligible_liquid_investments"},
    "balance_sheet_detail": {"total_debt"},
    "borrowings_note": {"total_debt", "interest_expense"},
    "primary_income_detail": {"operating_income", "ebitda"},
}


def _section(lines: list[str]) -> str | None:
    text = "\n".join(lines)
    if "function-wise classification" in text.casefold():
        return "function_wise_statement"
    if re.search(
        r"overview of the (?:consolidated|standalone) financial results",
        text,
        re.IGNORECASE,
    ):
        return "management_review"
    if re.search(r"finance costs? consists? of", text, re.IGNORECASE):
        return "finance_cost_note"
    if "changes in lease liabilities" in text.casefold():
        return "lease_note"
    if re.search(_CURRENT_INVESTMENTS, text, re.IGNORECASE | re.MULTILINE):
        return "investment_note"
    if re.search(
        r"(?:consolidated|standalone) balance sheet",
        "\n".join(lines[:9]),
        re.IGNORECASE,
    ):
        return "balance_sheet_detail"
    if re.search(
        r"^(?:consolidated|standalone) statement of profit and loss$",
        text,
        re.IGNORECASE | re.MULTILINE,
    ):
        return "primary_income_detail"
    if (
        "no outstanding borrowings" in text.casefold()
        and "liquidity risk" in text.casefold()
    ):
        return "borrowings_note"
    return None


def _annual_pair(lines: list[str], start: int) -> tuple[str, str] | None:
    for index in range(start, min(len(lines), start + 13)):
        row = lines[index]
        if not re.search(
            r"as at|year ended|particulars|march",
            " ".join(lines[max(start, index - 2) : index + 1]),
            re.IGNORECASE,
        ):
            continue
        years = _YEARS.findall(row)
        if len(years) == 2 and int(years[0]) - int(years[1]) == 1:
            return years[0], years[1]
    return None


def _metric(label: str, section: str, side: str | None) -> str | None:
    label_key = re.sub(r"[^a-z]+", " ", label.casefold()).strip()
    if section == "function_wise_statement":
        key = normalize_metric_label(label)
        return (
            key
            if key
            in {
                "operating_income",
                "gross_profit",
                "ebitda",
                "cost_of_revenue",
                "total_operating_expenses",
            }
            else None
        )
    if section == "finance_cost_note":
        return _COMPONENTS.get(label_key)
    if section == "primary_income_detail":
        key = normalize_metric_label(label)
        if key in {"non_operating_other_income", "finance_costs", "profit_before_tax"}:
            return key
        for prefix in (
            "depreciation and amortisation expense",
            "depreciation and amortization expense",
        ):
            if label.casefold() == prefix or re.fullmatch(
                rf"{prefix}s?\s+[\d., and]+", label.casefold()
            ):
                return "depreciation_amortization"
    if section == "lease_note":
        return (
            _COMPONENTS.get(label_key)
            if label_key == "balance at the end of the year"
            else None
        )
    if section == "investment_note":
        if normalize_metric_label(label) == "eligible_liquid_investments":
            return "eligible_liquid_investments"
        if side == "current_investments" and label_key in _INVESTMENT_COMPONENTS:
            return "eligible_liquid_funds"
        return _COMPONENTS.get(label_key) if side == "current_investments" else None
    if section == "balance_sheet_detail":
        key = normalize_metric_label(label)
        if key in {"total_debt", "total_borrowings"}:
            return key
        if label_key == "total lease liabilities":
            return "total_lease_liabilities"
        if side and re.search(
            r"(?:convertible|redeemable) preference shares|perpetual (?:notes|securities)",
            label_key,
        ):
            return "convertible_preference_share_liability"
        if side and label_key in {
            "loans and borrowings",
            "bank borrowings",
            "interest bearing loans and borrowings",
        }:
            return f"{side}_borrowings"
        if (
            label_key
            in {"borrowings", "lease liabilities", "interest bearing borrowings"}
            and side
        ):
            return f"{side}_{'lease_liabilities' if label_key == 'lease liabilities' else 'borrowings'}"
    return None


def extract_disclosures(
    pdf_bytes: bytes,
    pages: list[PageText],
    primary: list[FinancialValue],
) -> list[FinancialValue]:
    """Inspect only candidate pages for unresolved inputs. Never OCR additional pages."""
    wanted = set().union(*_TARGETS.values())
    periods = {
        (v.scope, v.reporting_period)
        for v in primary
        if v.normalized_metric_id == "revenue"
        and v.value is not None
        and not v.warnings
    }
    usable = {
        (v.scope, v.reporting_period, v.normalized_metric_id)
        for v in primary
        if v.value is not None and not v.warnings
    }
    missing = {
        metric
        for scope, period in periods
        for metric in wanted
        if (scope, period, metric) not in usable
    }
    candidates = [
        p
        for p in pages
        if p.hidden_text_fraction < 0.1 and _TITLE.search(" ".join(p.text.split()))
    ]
    rupee_symbols = {
        s
        for p in pages
        for s in re.findall(r"Indian Rupees?\s*\(([A-Z])\)", p.text, re.IGNORECASE)
    }
    primary_currencies = Counter(v.currency for v in primary if v.currency)
    default_currency = primary_currencies.most_common(1)[0][0] if len(primary_currencies) == 1 else None
    values = []
    if not candidates:
        return values
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        last_header = None
        for p in candidates:
            page = pdf.pages[p.page_number - 1]
            lines = (page.extract_text() or "").splitlines()
            values.extend(_dated_disclosures(lines, p, default_currency=default_currency))
            values.extend(_carrying_value_evidence(lines, p, rupee_symbols))
            section = _section(lines)
            if section is None or not (_TARGETS[section] & missing):
                continue
            headings = " ".join(lines[:8])
            if section in {"management_review", "function_wise_statement"}:
                headings = " ".join(
                    line
                    for line in lines
                    if re.search(
                        r"overview of the|function[- ]wise classification",
                        line,
                        re.IGNORECASE,
                    )
                )
            explicit = _SCOPE.search(headings)
            context = " ".join(lines)
            scope = (
                StatementScope(explicit[1].lower())
                if explicit
                else StatementScope.UNKNOWN
            )
            if (
                section == "borrowings_note"
                and scope is StatementScope.UNKNOWN
                and re.search(
                    r"\bthe group has no outstanding borrowings\b",
                    context,
                    re.IGNORECASE,
                )
            ):
                scope = StatementScope.CONSOLIDATED
            if scope is StatementScope.UNKNOWN:
                continue
            matching = [
                v for v in primary if v.scope is scope and v.currency and v.unit_scale
            ]
            if not matching:
                continue
            if len(rupee_symbols) == 1:
                glyph = re.escape(next(iter(rupee_symbols)))
                context = re.sub(rf"\({glyph}\s+crores?\)", "(INR crore)", context)
            # Read units from the table caption. A balance-sheet continuation may
            # use the same unit as the adjacent primary balance sheet.
            captions = _UNIT_CAPTION.findall(context)
            currency = _currency_and_symbol(" ".join(captions))[0]
            scale = _unit_scale(" ".join(captions))
            if section in {"balance_sheet_detail", "borrowings_note"} and not (
                currency and scale
            ):
                currency, scale = Counter(
                    (v.currency, v.unit_scale) for v in matching
                ).most_common(1)[0][0]
            if not currency or not scale:
                continue

            def add(
                metric,
                label,
                amount,
                year,
                line,
                basis="reported",
                period_label=None,
                *,
                p=p,
                scope=scope,
                section=section,
                currency=currency,
                scale=scale,
            ):
                if amount is None or year is None:
                    return
                statement = (
                    StatementType.BALANCE_SHEET
                    if section
                    in {
                        "investment_note",
                        "lease_note",
                        "balance_sheet_detail",
                        "borrowings_note",
                    }
                    else StatementType.INCOME_STATEMENT
                )
                values.append(
                    FinancialValue(
                        statement,
                        label,
                        metric,
                        amount,
                        year,
                        period_label or year,
                        currency,
                        None,
                        scale,
                        p.page_number,
                        f"p{p.page_number}-{section}-line-{line + 1}",
                        ExtractionMethod.PDF_TEXT,
                        scope=scope,
                        printed_page_number=p.printed_page_number,
                        resolution={
                            "disclosure_type": section,
                            "accounting_basis": basis,
                            "method": "reported",
                        },
                    )
                )

            if section == "management_review":
                _management_rows(lines, matching, currency, scale, add)
                continue
            if section == "borrowings_note":
                # The narrative asserts zero at the current reporting date only.
                pattern = re.compile(
                    r"\b((?:the group|the company) has no outstanding borrowings)\b(?:\s+as at\s+\w+\s+\d{1,2},?\s+(20\d{2})|\.\s*(?:The\b[^.]*\.\s*){0,2}As at\s+\w+\s+\d{1,2},?\s+(20\d{2}))",
                    re.IGNORECASE,
                )
                match = pattern.search(context)
                if match is None:
                    # Fallback for two-column narrative pages without relying on fixed half-page splits only.
                    for x0, x1 in ((0, page.width / 2), (page.width / 2, page.width)):
                        column_text = page.crop((x0, 0, x1, page.height)).extract_text() or ""
                        match = pattern.search(" ".join(column_text.split()))
                        if match is not None:
                            break
                if match:
                    index = next(
                        i
                        for i, line in enumerate(lines)
                        if "no outstanding borrowings" in line.lower()
                    )
                    add(
                        "total_borrowings",
                        match[1],
                        Decimal(0),
                        match[2] or match[3],
                        index,
                    )
                continue
            start = 0
            patterns = {
                "finance_cost_note": "finance costs? consists? of",
                "lease_note": "changes in lease liabilities",
                "investment_note": _CURRENT_INVESTMENTS,
            }
            if section in patterns:
                start = next(
                    i
                    for i, line in enumerate(lines)
                    if re.search(patterns[section], line, re.IGNORECASE)
                )
            years = _annual_pair(lines, start)
            if not years and section == "investment_note":
                years = _annual_pair(lines, 0)
            if (
                not years
                and section == "balance_sheet_detail"
                and last_header
                and last_header[0] == p.page_number - 1
                and last_header[1] is scope
            ):
                years = last_header[2]
            if not years:
                continue
            if re.search(
                r"\b(?:restate\w*|re[- ]presented|quarter ended)\b",
                " ".join(lines[start : start + 8]),
                re.IGNORECASE,
            ):
                continue
            if section == "balance_sheet_detail":
                last_header = (p.page_number, scope, years)
            header = " ".join(lines[start : start + 8])
            dates = {
                year: date
                for date, year in re.findall(
                    rf"\b({_MONTH_DAY}\s+(20\d{{2}}))\b", header
                )
            }
            if len(dates) == 1 and re.search(
                r"(?:as at|year ended)\s+" + _MONTH_DAY, header, re.IGNORECASE
            ):
                date_text = next(iter(dates.values()))
                dates = {year: date_text[:-4] + year for year in years}
            side = "current_investments" if section == "investment_note" else None
            words = (
                page.extract_words(x_tolerance=1)
                if section == "balance_sheet_detail"
                else []
            )
            for index, line in enumerate(lines[start:], start):
                section_header = _LIABILITIES.fullmatch(line.replace("N on", "Non"))
                if section_header and section == "balance_sheet_detail":
                    side = (
                        "non_current"
                        if "non" in section_header[1].casefold()
                        else "current"
                    )
                if (
                    section == "finance_cost_note"
                    and index > start
                    and re.match(r"^\d+\s*\)", line)
                ):
                    break
                pair = _PAIR.fullmatch(line)
                if not pair:
                    continue
                label = (
                    re.sub(r"\s+\d+(?:\.\d+)?$", "", pair[1])
                    if section in {"balance_sheet_detail", "function_wise_statement"}
                    else pair[1]
                )
                metric = _metric(label, section, side)
                if metric:
                    raw_values = list(pair.groups()[1:])
                    if section == "balance_sheet_detail" and re.fullmatch(
                        r"\d{3}", raw_values[0]
                    ):
                        # A separated leading group could also be a note number.
                        # Only recover it when the two fragments are adjacent on the page.
                        fragments = re.search(r"\s(\d{1,3})$", pair[1])
                        if fragments:
                            for word in words:
                                if word["text"] == raw_values[0] and any(
                                    marker["text"] == raw_values[1]
                                    and abs(marker["top"] - word["top"]) < 2
                                    for marker in words
                                ):
                                    lead = any(
                                        other["text"] == fragments[1]
                                        and abs(other["top"] - word["top"]) < 2
                                        and 0 <= word["x0"] - other["x1"] <= 2.5
                                        for other in words
                                    )
                                    if lead:
                                        raw_values[0] = (
                                            f"{fragments[1]},{raw_values[0]}"
                                        )
                                        break
                    for year, raw in zip(years, raw_values, strict=True):
                        add(
                            metric,
                            label,
                            parse_financial_number(raw)[0],
                            year,
                            index,
                            period_label=dates.get(year),
                        )
    return values


def _dated_disclosures(
    lines: list[str],
    page: PageText,
    *,
    default_currency: str | None = None,
) -> list[FinancialValue]:
    """Accept narrowly phrased historical facts from scoped financial statement notes."""
    heading = " ".join(lines[:5]).replace("N otes", "Notes")
    scope = re.search(
        r"notes (?:forming part of|to) (?:the )?(consolidated|standalone) financial statements",
        heading,
        re.IGNORECASE,
    )
    if not scope:
        return []
    result = []
    for metric, phrase in _DATED_DISCLOSURES.items():
        monetary = metric not in {
            "payment_default",
            "inability_to_meet_current_obligations",
        }
        amount_pattern = (
            rf"\s+(?P<money>(?:₹|INR|USD|EUR|GBP)\s*(?P<amount>{_NUMBER})\s*\w+)"
            if monetary
            else ""
        )
        for index in range(len(lines)):
            statement = " ".join(lines[index : index + 3])
            match = re.match(
                rf"\s*(?:[•]\s*)?{phrase}{amount_pattern}\s+(?:as at|as of|on)\s+(?P<date>{_MONTH_DAY}\s+(?P<year>20\d{{2}}))\s*\.",
                statement,
                re.IGNORECASE,
            )
            if not match:
                continue
            currency, unit, amount = default_currency, "unit", Decimal(1)
            if monetary:
                currency = _currency_and_symbol(match["money"])[0]
                unit = _unit_scale(match["money"])
                amount = parse_financial_number(match["amount"])[0]
                if not (currency and unit and amount is not None):
                    continue
            result.append(
                FinancialValue(
                    StatementType.BALANCE_SHEET,
                    match[0].strip(),
                    metric,
                    amount,
                    match["year"],
                    match["date"],
                    currency,
                    None,
                    unit,
                    page.page_number,
                    f"p{page.page_number}-financial-note-line-{index + 1}",
                    ExtractionMethod.PDF_TEXT,
                    scope=StatementScope(scope[1].lower()),
                    printed_page_number=page.printed_page_number,
                    resolution={
                        "disclosure_type": "borrowings_note"
                        if monetary
                        else "verified_financial_distress",
                        "accounting_basis": "reported",
                        "method": "explicit_dated_statement",
                    },
                )
            )
    return result


def _carrying_value_evidence(
    lines: list[str], page: PageText, rupee_symbols: set[str]
) -> list[FinancialValue]:
    """Corroborate liabilities with carrying values, never with undiscounted maturities."""
    headings = " ".join(lines[:5])
    scope = _SCOPE.search(headings)
    title = re.compile(
        rf"the carrying value of financial instruments by categories as at ({_MONTH_DAY}\s+(20\d{{2}}))",
        re.IGNORECASE,
    )
    table = next(
        ((i, m) for i, line in enumerate(lines) if (m := title.search(line))), None
    )
    if not scope or not table:
        return []
    start, date_match = table
    caption = " ".join(lines[start + 1 : start + 5])
    for glyph in rupee_symbols:
        caption = re.sub(rf"\({re.escape(glyph)}\s+crores?\)", "(INR crore)", caption)
    currency = _currency_and_symbol(caption)[0]
    scale = _unit_scale(caption)
    if not currency or not scale:
        return []
    labels = {
        "lease liabilities": "total_lease_liabilities",
        "other financial liabilities": "other_financial_liabilities_carrying_value",
    }
    result = []
    liabilities = False
    for index in range(start + 1, len(lines)):
        line = lines[index].strip()
        if line.casefold() == "financial liabilities":
            liabilities = True
            continue
        if not liabilities:
            continue
        match = re.fullmatch(rf"(.+?)\s+(?:(?:{_NUMBER})\s+)+({_NUMBER})", line)
        if not match or match[1].casefold() not in labels:
            continue
        amount = parse_financial_number(match[2])[0]
        if amount is not None:
            result.append(
                FinancialValue(
                    StatementType.BALANCE_SHEET,
                    match[1],
                    labels[match[1].casefold()],
                    amount,
                    date_match[2],
                    date_match[1],
                    currency,
                    None,
                    scale,
                    page.page_number,
                    f"p{page.page_number}-financial-instruments-line-{index + 1}",
                    ExtractionMethod.PDF_TEXT,
                    scope=StatementScope(scope[1].lower()),
                    printed_page_number=page.printed_page_number,
                    resolution={
                        "disclosure_type": "financial_instruments_carrying_value",
                        "accounting_basis": "reported",
                        "method": "reported",
                    },
                )
            )
    return result


def _management_rows(lines, primary, currency, scale, add) -> None:
    # Some annual-review headings use custom-font glyphs. Prove each amount
    # column by matching its revenue against a distinct validated primary year.
    matches = {
        v.value: v.reporting_period
        for v in primary
        if v.normalized_metric_id == "revenue"
        and v.currency == currency
        and v.unit_scale == scale
        and not v.warnings
    }
    trailing_numbers = re.compile(rf"^(.*?)\s+((?:(?:{_NUMBER})\s+)*(?:{_NUMBER}))$")
    for i, line in enumerate(lines):
        if not line.casefold().startswith("revenue from operations "):
            continue
        rev_match = trailing_numbers.fullmatch(line.strip())
        if not rev_match:
            continue
        amounts = re.findall(_NUMBER, rev_match[2])
        if len(amounts) < 2:
            continue
        # Match distinct consecutive validated primary revenue years to derive column indices dynamically.
        matched_cols = [
            (idx, matches[parsed])
            for idx, raw in enumerate(amounts)
            if (parsed := parse_financial_number(raw)[0]) in matches
        ]
        pair = next(
            (
                (curr, prev)
                for curr in matched_cols
                for prev in matched_cols
                if curr[1].isdecimal()
                and prev[1].isdecimal()
                and int(curr[1]) - int(prev[1]) == 1
            ),
            None,
        )
        if pair is None:
            continue
        (current_idx, current), (prior_idx, prior) = pair
        ebit_prefix = re.compile(
            r"^(Earnings before interest and tax \(EBIT\) \(Before other income\))\s+(.+)$",
            re.IGNORECASE,
        )
        ebit = None
        for j in range(i + 1, min(i + 5, len(lines))):
            m = ebit_prefix.fullmatch(lines[j].strip())
            if m:
                ebit_amounts = re.findall(_NUMBER, m[2])
                if len(ebit_amounts) == len(amounts):
                    ebit = (j, m[1], ebit_amounts)
                    break
        if ebit:
            j, label, ebit_amounts = ebit
            for year, val in ((current, ebit_amounts[current_idx]), (prior, ebit_amounts[prior_idx])):
                add(
                    "operating_income",
                    label,
                    parse_financial_number(val)[0],
                    year,
                    j,
                    "management_before_other_income_excluding_disclosed_one_offs",
                )
