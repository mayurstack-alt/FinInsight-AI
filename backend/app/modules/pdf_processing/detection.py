"""Candidate discovery, contextual page classification, and statement boundaries."""

from __future__ import annotations

import re

from app.modules.pdf_processing.models import (
    CandidatePage,
    PageClassification,
    PageText,
    PageType,
    StatementDetection,
    StatementScope,
    StatementType,
)

_STATEMENT_RULES: dict[
    StatementType, tuple[tuple[str, ...], tuple[tuple[str, str], ...]]
] = {
    StatementType.INCOME_STATEMENT: (
        (
            r"\bincome statement\b",
            r"\bstatement of (?:profit and loss|profit or loss)\b",
            r"\bprofit and loss account\b",
            r"\bstatement of operations\b",
            r"\bstatement of comprehensive income\b",
            r"\bprofit and loss statement\b",
        ),
        (
            ("revenue", r"\b(?:revenue|turnover|net sales|sales)\b"),
            ("expenses", r"\b(?:expenses?|cost of sales|operating costs?)\b"),
            ("profit_loss", r"\b(?:profit|loss|earnings)\b"),
            ("period", r"\b(?:year|period) ended\b|\b20\d{2}\b"),
        ),
    ),
    StatementType.BALANCE_SHEET: (
        (
            r"\bbalance sheet\b",
            r"\bstatement of (?:financial position|assets and liabilities)\b",
            r"\bfinancial position\b",
        ),
        (
            ("assets", r"\b(?:total )?assets?\b"),
            ("liabilities", r"\b(?:total )?liabilit(?:y|ies)\b"),
            ("equity", r"\b(?:shareholders'?|stockholders'? )?equity\b"),
            ("period", r"\b(?:as at|as of|at)\s+.{0,20}20\d{2}\b|\b20\d{2}\b"),
        ),
    ),
    StatementType.CASH_FLOW_STATEMENT: (
        (
            r"\bcash flow statement\b",
            r"\bstatement of cash flow\b",
            r"\bstatement of cash flows?\b",
            r"\bcash flows? from operating activities\b",
        ),
        (
            ("operating", r"\boperating activities\b"),
            ("investing", r"\binvesting activities\b"),
            ("financing", r"\bfinancing activities\b"),
            ("cash", r"\b(?:cash equivalents?|net cash)\b"),
        ),
    ),
    StatementType.CHANGES_IN_EQUITY: (
        (
            r"\bstatement of changes in (?:equity|shareholders'? equity)\b",
            r"\bchanges in equity\b",
            r"\bstatement of (?:stockholders'? equity|changes in shareholders'? funds)\b",
        ),
        (
            ("opening_balance", r"\bopening balance\b"),
            ("closing_balance", r"\bclosing balance\b|\bbalance at (?:the )?end\b"),
            (
                "movements",
                r"\b(?:dividends?|comprehensive income|share capital|reserves?)\b",
            ),
            ("period", r"\b(?:year|period) ended\b|\b20\d{2}\b"),
        ),
    ),
}

_TOC = re.compile(
    r"\b(contents|table of contents|index to the financial statements)\b", re.IGNORECASE
)
_AUDITOR = re.compile(
    r"\b(independent auditor|auditor'?s report|report of the independent auditor|opinion section)\b",
    re.IGNORECASE,
)
_NOTES = re.compile(
    r"\bnotes? to (?:the )?(?:consolidated |standalone |financial )*financial statements\b",
    re.IGNORECASE,
)
_NOTES_HEADING = re.compile(
    r"^(?:notes?\s+(?:to|forming part of)\s+(?:the\s+)?(?:consolidated\s+|standalone\s+)?financial statements\b|"
    r"notes?\s+\d+(?:\.\d+)?[.:–-]\s*)",
    re.IGNORECASE,
)
_MDA = re.compile(
    r"\b(management discussion and analysis|management'?s discussion|management review)\b",
    re.IGNORECASE,
)
_TOC_LEADERS = re.compile(r"(?:\.{3,}|·{3,}|_{3,})\s*\d{1,4}\s*$", re.MULTILINE)
_NUMBER = re.compile(
    r"(?<![A-Za-z0-9])(?:\(?[-−]?[$₹€£]?\s*\d[\d,.]*|\d[\d,.]*)\s*\)?%?|[—–]"
)
_PERIOD = re.compile(
    r"\b(?:FY\s*)?20\d{2}(?:\s*[-/]\s*\d{2,4})?\b|\b(?:year|period) ended\b",
    re.IGNORECASE,
)
_SCOPE_CONSOLIDATED = re.compile(
    r"\b(consolidated|group financial statements)\b", re.IGNORECASE
)
_SCOPE_STANDALONE = re.compile(
    r"\b(standalone|stand-alone|separate financial statements)\b", re.IGNORECASE
)

_ROW_LABELS: dict[StatementType, tuple[str, ...]] = {
    StatementType.BALANCE_SHEET: (
        "assets",
        "liabilities",
        "equity",
        "share capital",
        "reserves",
        "borrowings",
        "receivables",
        "inventories",
        "cash and cash equivalents",
        "property, plant",
    ),
    StatementType.INCOME_STATEMENT: (
        "revenue",
        "income",
        "expenses",
        "cost of",
        "profit",
        "loss",
        "tax",
        "earnings",
    ),
    StatementType.CASH_FLOW_STATEMENT: (
        "operating activities",
        "investing activities",
        "financing activities",
        "cash equivalents",
        "cash generated",
        "net cash",
        "beginning balance",
        "ending balance",
    ),
    StatementType.CHANGES_IN_EQUITY: (
        "share capital",
        "reserves",
        "opening balance",
        "closing balance",
        "dividends",
        "comprehensive income",
        "retained earnings",
    ),
}


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold())


def _primary_heading(text: str, kind: StatementType) -> bool:
    title = _normalized(text).strip()
    title = re.sub(r"^(?:consolidated|standalone|stand-alone|group)\s+", "", title)
    return any(re.match(pattern, title, re.IGNORECASE) for pattern in _STATEMENT_RULES[kind][0]
               if pattern != r"\bcash flows? from operating activities\b")


def _scope_for(
    text: str, inherited: StatementScope = StatementScope.UNKNOWN
) -> StatementScope:
    consolidated = bool(_SCOPE_CONSOLIDATED.search(text))
    standalone = bool(_SCOPE_STANDALONE.search(text))
    if consolidated != standalone:
        return (
            StatementScope.CONSOLIDATED if consolidated else StatementScope.STANDALONE
        )
    return inherited


def _statement_evidence(
    text: str, statement_type: StatementType
) -> tuple[list[str], bool]:
    headings, cues = _STATEMENT_RULES[statement_type]
    normalized = _normalized(text)
    heading = any(re.search(pattern, normalized, re.IGNORECASE) for pattern in headings)
    evidence = [
        name for name, pattern in cues if re.search(pattern, normalized, re.IGNORECASE)
    ]
    if heading:
        evidence.insert(0, "statement_heading")
    # Table structure requires multiple numeric cells across several lines, not a single figure.
    numeric_lines = sum(
        1 for line in text.splitlines() if len(_NUMBER.findall(line)) >= 2
    )
    if numeric_lines >= 2:
        evidence.append("multirow_numeric_structure")
    elif numeric_lines == 1:
        evidence.append("numeric_table_row")
    if _PERIOD.search(text):
        evidence.append("reporting_period")
    # Keep a heading-only mention from an auditor/contents page from becoming a statement.
    cue_count = len([item for item in evidence if item in {name for name, _ in cues}])
    accepted = (
        heading
        and (
            cue_count >= 3
            or cue_count >= 2
            and (numeric_lines >= 1 or "reporting_period" in evidence)
        )
    ) or (not heading and cue_count >= 3 and numeric_lines >= 2)
    return evidence, accepted


def identify_candidate_pages(pages: list[PageText]) -> list[CandidatePage]:
    """Return possible statement pages without claiming they are actual statements."""
    candidates: list[CandidatePage] = []
    for page in pages:
        text = page.analysis_text
        if not text.strip():
            continue
        possible: list[StatementType] = []
        evidence: set[str] = set()
        for statement_type in StatementType:
            statement_evidence, _accepted = _statement_evidence(text, statement_type)
            headings = _STATEMENT_RULES[statement_type][0]
            has_heading = any(
                re.search(pattern, text, re.IGNORECASE) for pattern in headings
            )
            cue_count = sum(
                1
                for name, pattern in _STATEMENT_RULES[statement_type][1]
                if re.search(pattern, text, re.IGNORECASE)
            )
            if (
                has_heading
                or cue_count >= 2
                or "multirow_numeric_structure" in statement_evidence
                and cue_count >= 1
            ):
                possible.append(statement_type)
                evidence.update(statement_evidence)
        if possible:
            candidates.append(
                CandidatePage(
                    page.page_number,
                    min(1.0, 0.35 + len(evidence) * 0.08),
                    possible,
                    sorted(evidence),
                )
            )
    return candidates


def _base_page_type(text: str) -> tuple[PageType, float, list[str]]:
    normalized = _normalized(text)
    has_table_structure = (
        sum(1 for line in text.splitlines() if len(_NUMBER.findall(line)) >= 2) >= 2
    )
    if _TOC.search(text) or len(_TOC_LEADERS.findall(text)) >= 2:
        return PageType.TABLE_OF_CONTENTS, 0.92, ["contents_heading_or_leaders"]
    has_statement_heading = any(
        any(
            re.search(pattern, text, re.IGNORECASE)
            for pattern in _STATEMENT_RULES[kind][0]
        )
        for kind in StatementType
    )
    if _AUDITOR.search(text) and not (has_statement_heading and has_table_structure):
        return PageType.AUDITOR_REPORT, 0.9, ["auditor_report_heading"]
    if _MDA.search(text):
        return PageType.MANAGEMENT_DISCUSSION, 0.88, ["management_discussion_heading"]
    if _NOTES.search("\n".join(text.splitlines()[:8])) and not (has_statement_heading and has_table_structure):
        return PageType.NOTES, 0.86, ["notes_section_heading"]
    if _SCOPE_CONSOLIDATED.search(normalized) and re.search(
        r"\bfinancial statements\b", normalized
    ):
        return (
            PageType.CONSOLIDATED_FINANCIAL_STATEMENTS,
            0.7,
            ["consolidated_section_context"],
        )
    if _SCOPE_STANDALONE.search(normalized) and re.search(
        r"\bfinancial statements\b", normalized
    ):
        return (
            PageType.STANDALONE_FINANCIAL_STATEMENTS,
            0.7,
            ["standalone_section_context"],
        )
    return PageType.OTHER, 0.4, []


def classify_candidate_pages(
    pages: list[PageText], candidates: list[CandidatePage] | None = None
) -> list[PageClassification]:
    """Classify page roles using page evidence and neighbouring section context."""
    candidates = (
        candidates if candidates is not None else identify_candidate_pages(pages)
    )
    candidate_by_page = {item.page_number: item for item in candidates}
    results: list[PageClassification] = []
    inherited_scope = StatementScope.UNKNOWN
    section_type = PageType.OTHER
    for page in pages:
        text = page.analysis_text
        page_type, confidence, evidence = _base_page_type(text)
        headings = text.splitlines()[:20] if page.ocr_text else [
            block.text for block in page.blocks
            if block.block_type == "text" and block.bbox[1] < (page.page_height or 0) * 0.38
        ] or text.splitlines()[:10]
        titles = {kind for kind in StatementType if any(_primary_heading(line, kind) for line in headings)}
        if any(_NOTES_HEADING.match(line.strip()) for line in headings) and not titles:
            page_type, confidence, evidence = PageType.NOTES, 0.9, ["notes_section_heading"]
        if page_type in {
            PageType.CONSOLIDATED_FINANCIAL_STATEMENTS,
            PageType.STANDALONE_FINANCIAL_STATEMENTS,
        }:
            inherited_scope = _scope_for(text)
            section_type = page_type
        elif page_type in {
            PageType.TABLE_OF_CONTENTS,
            PageType.AUDITOR_REPORT,
            PageType.NOTES,
            PageType.MANAGEMENT_DISCUSSION,
        }:
            section_type = page_type
            inherited_scope = StatementScope.UNKNOWN

        statement_type: StatementType | None = None
        scope = _scope_for(text, inherited_scope)
        accepted_options: list[tuple[StatementType, list[str], bool]] = []
        for kind in StatementType:
            statement_evidence, accepted = _statement_evidence(text, kind)
            title_with_annual_table = kind in titles and {
                "multirow_numeric_structure", "reporting_period"
            }.issubset(statement_evidence)
            if title_with_annual_table or (accepted and (kind in titles or "\n" not in text)):
                accepted_options.append((kind, statement_evidence, accepted))
        candidate = candidate_by_page.get(page.page_number)
        # A candidate needs direct statement evidence. It cannot override known TOC/auditor/notes pages.
        if (
            candidate
            and accepted_options
            and page_type
            not in {
                PageType.TABLE_OF_CONTENTS,
                PageType.AUDITOR_REPORT,
                PageType.NOTES,
                PageType.MANAGEMENT_DISCUSSION,
            }
        ):
            accepted_options.sort(
                key=lambda item: (
                    item[0] in titles,
                    "statement_heading" in item[1],
                    len(item[1]),
                ),
                reverse=True,
            )
            statement_type, statement_evidence, _ = accepted_options[0]
            page_type = PageType.FINANCIAL_STATEMENT
            # Heuristic ranking only; confidence is not statistically calibrated.
            confidence = min(0.95, 0.55 + 0.07 * len(statement_evidence))
            evidence.extend(statement_evidence)
        elif page_type is PageType.OTHER and section_type in {
            PageType.CONSOLIDATED_FINANCIAL_STATEMENTS,
            PageType.STANDALONE_FINANCIAL_STATEMENTS,
        }:
            page_type = section_type
            confidence = 0.6
            evidence.append("inherited_section_context")
        results.append(
            PageClassification(
                page_number=page.page_number,
                page_type=page_type,
                statement_type=statement_type,
                scope=scope,
                confidence=confidence,
                evidence=sorted(set(evidence)),
                is_candidate=candidate is not None,
            )
        )
    return results


def _continuation_evidence(
    text: str, statement_type: StatementType
) -> tuple[bool, list[str]]:
    normalized = _normalized(text)
    if not normalized or len(normalized) < 30:
        return False, []
    labels = [label for label in _ROW_LABELS[statement_type] if label in normalized]
    numeric_lines = sum(1 for line in text.splitlines() if _NUMBER.search(line))
    has_period = bool(_PERIOD.search(text))
    accepted = len(labels) >= 2 and numeric_lines >= 2
    evidence = ["statement_row_labels"] if labels else []
    if numeric_lines >= 2:
        evidence.append("continued_numeric_rows")
    if has_period:
        evidence.append("reporting_period")
    return accepted, evidence


def identify_complete_statements(
    pages: list[PageText], classifications: list[PageClassification]
) -> tuple[list[StatementDetection], list[PageClassification]]:
    """Group statement starts and evidence-backed continuation pages across layout changes."""
    by_page = {item.page_number: item for item in classifications}
    pages_by_number = {item.page_number: item for item in pages}
    statement_hits: list[
        tuple[int, StatementType, StatementScope, float, list[str]]
    ] = []
    for page_number, classification in by_page.items():
        if (
            classification.page_type is PageType.FINANCIAL_STATEMENT
            and classification.statement_type
        ):
            statement_hits.append(
                (
                    page_number,
                    classification.statement_type,
                    classification.scope,
                    classification.confidence,
                    classification.evidence,
                )
            )

    statement_hits.sort(key=lambda item: item[0])
    # Extend each statement to directly following pages that are not section boundaries or new statements.
    claimed_pages: set[int] = set()
    for start_page, kind, scope, confidence, evidence in statement_hits:
        if start_page in claimed_pages:
            continue
        group = [(start_page, kind, scope, confidence, evidence)]
        claimed_pages.add(start_page)
        next_page = start_page + 1
        while next_page in by_page:
            current = by_page[next_page]
            if current.page_type in {
                PageType.TABLE_OF_CONTENTS,
                PageType.AUDITOR_REPORT,
                PageType.NOTES,
                PageType.MANAGEMENT_DISCUSSION,
            }:
                break
            if current.page_type is PageType.FINANCIAL_STATEMENT:
                if current.statement_type is not kind or (
                    scope is not StatementScope.UNKNOWN
                    and current.scope not in {scope, StatementScope.UNKNOWN}
                ):
                    break
                group.append(
                    (
                        next_page,
                        kind,
                        current.scope,
                        current.confidence,
                        current.evidence,
                    )
                )
                claimed_pages.add(next_page)
                next_page += 1
                continue
            page = pages_by_number[next_page]
            accepted, continuation_evidence = _continuation_evidence(
                page.analysis_text, kind
            )
            if not accepted:
                break
            inherited = scope if scope is not StatementScope.UNKNOWN else current.scope
            current.page_type = PageType.FINANCIAL_STATEMENT
            current.statement_type = kind
            current.scope = inherited
            current.confidence = 0.62
            current.evidence = sorted(
                set(
                    current.evidence + ["inferred_continuation"] + continuation_evidence
                )
            )
            group.append(
                (next_page, kind, inherited, current.confidence, current.evidence)
            )
            claimed_pages.add(next_page)
            next_page += 1

        pages_in_group = [hit[0] for hit in group]
        resolved_scope = scope
        if resolved_scope is StatementScope.UNKNOWN:
            scopes = {hit[2] for hit in group if hit[2] is not StatementScope.UNKNOWN}
            if len(scopes) == 1:
                resolved_scope = scopes.pop()
        for page_number in pages_in_group:
            by_page[page_number].scope = resolved_scope

    # Rebuild page groups from the enriched classifications, keyed by type and scope and separated by gaps.
    grouped: list[StatementDetection] = []
    ordered = sorted(
        (
            item
            for item in classifications
            if item.page_type is PageType.FINANCIAL_STATEMENT and item.statement_type
        ),
        key=lambda item: item.page_number,
    )
    groups: list[list[PageClassification]] = []
    for hit in ordered:
        if (
            groups
            and hit.page_number == groups[-1][-1].page_number + 1
            and hit.statement_type == groups[-1][-1].statement_type
            and hit.scope == groups[-1][-1].scope
        ):
            groups[-1].append(hit)
        else:
            groups.append([hit])
    for group in groups:
        first = group[0]
        kind = first.statement_type
        assert kind is not None
        start_page = first.page_number
        scope = first.scope
        statement_id = f"{kind.value}:{scope.value}:{start_page}"
        grouped.append(
            StatementDetection(
                statement_type=kind,
                page_numbers=[item.page_number for item in group],
                start_page=start_page,
                end_page=group[-1].page_number,
                confidence=round(
                    sum(item.confidence for item in group) / len(group), 2
                ),
                evidence=sorted(
                    {evidence for item in group for evidence in item.evidence}
                ),
                scope=scope,
                statement_id=statement_id,
            )
        )
    return grouped, classifications


def analyze_pages(
    pages: list[PageText],
) -> tuple[list[CandidatePage], list[PageClassification], list[StatementDetection]]:
    candidates = identify_candidate_pages(pages)
    classifications = classify_candidate_pages(pages, candidates)
    statements, classifications = identify_complete_statements(pages, classifications)
    return candidates, classifications, statements


def detect_financial_statements(pages: list[PageText]) -> list[StatementDetection]:
    """Backward-compatible entry point returning complete statement detections."""
    return analyze_pages(pages)[2]
