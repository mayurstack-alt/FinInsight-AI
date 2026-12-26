"""Authenticated read-only APIs for persisted dashboard results."""

import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user, get_db, verify_report_ownership
from app.core.errors import ApplicationError
from app.core.rate_limit import limit_by_authenticated_user, limit_by_ip
from app.modules.auth.service import AuthenticatedUser
from app.modules.financial_analysis.dashboard_contract import (
    load_dashboard_contract,
    load_recent_dashboard_contracts,
)
from app.modules.reports import service as report_service
from app.modules.reports.models import Report, ReportStatus
from app.schemas.dashboard import (
    EvidenceResponse,
    IndicatorsResponse,
    RatiosResponse,
    RecentReport,
    RecentReportsResponse,
    RisksResponse,
    StatementsResponse,
    SummaryResponse,
    TrendsResponse,
)

router = APIRouter(tags=["dashboard"], dependencies=[Depends(limit_by_ip), Depends(limit_by_authenticated_user)])


def _contract(report: Report, user: AuthenticatedUser, db: Session, attempt_id: UUID | None) -> dict:
    result = load_dashboard_contract(db, report.id, UUID(user.id), attempt_id=attempt_id)
    if result is None and attempt_id is not None:
        raise ApplicationError(404, "attempt_not_found", "Processing attempt not found")
    if result is not None:
        result["availability"] = "available"
        return result
    state = report.status.value
    return {
        "version": "fininsight_dashboard_v1", "report_id": str(report.id),
        "processing_attempt_id": None,
        "overview": {
            "company_name": report.company_name, "financial_year": None,
            "declared_reporting_period": report.reporting_period,
            "reporting_currency": None, "scope": None,
            "technical_status": state, "report_status": state, "attempt_status": None,
            "analysis_outcome": "processing_failed" if report.status == ReportStatus.FAILED else None,
        },
        "availability": "unavailable",
        "limitations": ["No successful financial analysis is available for this report."],
    }


def _base(contract: dict) -> dict:
    return {key: contract[key] for key in (
        "version", "report_id", "processing_attempt_id", "overview", "availability", "limitations"
    )}


def _dashboard(
    report: Annotated[Report, Depends(verify_report_ownership)],
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    attempt_id: Annotated[UUID | None, Query(description="Successful processing attempt UUID; defaults to latest successful")] = None,
) -> dict:
    return _contract(report, user, db, attempt_id)


@router.get("/reports/{report_id}/summary", response_model=SummaryResponse)
def summary(contract: Annotated[dict, Depends(_dashboard)]) -> dict:
    risks = contract.get("risks") or {}
    return {**_base(contract), "health": contract.get("health"), "risk_summary": {
        "availability": risks.get("availability"), "counts": risks.get("counts"),
        "detected_severity": risks.get("detected_severity"),
        "assessment": (contract.get("health") or {}).get("grade"),
    } if risks else None}


@router.get("/reports/{report_id}/indicators", response_model=IndicatorsResponse)
def indicators(contract: Annotated[dict, Depends(_dashboard)]) -> dict:
    return {**_base(contract), "indicators": contract.get("indicators", {})}


@router.get("/reports/{report_id}/statements", response_model=StatementsResponse)
def statements(contract: Annotated[dict, Depends(_dashboard)]) -> dict:
    return {**_base(contract), "statements": contract.get("statements", {})}


@router.get("/reports/{report_id}/ratios", response_model=RatiosResponse)
def ratios(contract: Annotated[dict, Depends(_dashboard)]) -> dict:
    return {**_base(contract), "ratios": contract.get("ratios", {})}


@router.get("/reports/{report_id}/trends", response_model=TrendsResponse)
def trends(contract: Annotated[dict, Depends(_dashboard)]) -> dict:
    return {**_base(contract), "trends": contract.get("trends", {})}


@router.get("/reports/{report_id}/risks", response_model=RisksResponse)
def risks(contract: Annotated[dict, Depends(_dashboard)]) -> dict:
    health = contract.get("health") or {}
    return {**_base(contract), "risks": contract.get("risks"),
            "scoring_caps": health.get("cap_explanations", [])}


@router.get("/reports/{report_id}/evidence", response_model=EvidenceResponse)
def evidence(contract: Annotated[dict, Depends(_dashboard)]) -> dict:
    found: dict[str, dict] = {}

    def collect(value: object) -> None:
        if isinstance(value, dict):
            if "source_page" in value and "metric_id" in value:
                found.setdefault(json.dumps(value, sort_keys=True, default=str), value)
            for nested in value.values():
                collect(nested)
        elif isinstance(value, list):
            for nested in value:
                collect(nested)

    for section in ("indicators", "statements", "ratios", "risks", "health"):
        collect(contract.get(section))
    return {**_base(contract), "evidence": list(found.values())}


@router.get("/recent-reports", response_model=RecentReportsResponse)
def recent_reports(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    status: ReportStatus | None = None,
    search: Annotated[str | None, Query(max_length=255)] = None,
) -> RecentReportsResponse:
    reports, total = report_service.list_reports(db, user, limit, offset, status, search=search)
    contracts = load_recent_dashboard_contracts(db, [item.id for item in reports], UUID(user.id))
    items = []
    for report in reports:
        contract = contracts.get(report.id) or {}
        health = contract.get("health") or {}
        items.append(RecentReport(
            report_id=report.id, company_name=report.company_name,
            reporting_period=report.reporting_period, uploaded_at=report.created_at,
            processing_status=report.status,
            financial_analysis_availability=(contract.get("overview") or {}).get("analysis_outcome") or "unavailable",
            health_score=health.get("overall_score"), grade=health.get("grade"),
        ))
    return RecentReportsResponse(
        items=items, total=total, limit=limit, offset=offset,
        has_more=offset + len(items) < total,
    )
