"""HTTP checks for the public dashboard projection and access boundaries."""

from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user, get_db
from app.core.rate_limit import limit_by_authenticated_user, limit_by_ip
from app.database import Base
from app.main import app
from app.modules.auth.models import Profile
from app.modules.auth.service import AuthenticatedUser
from app.modules.reports.models import (
    ProcessingJob,
    ProcessingJobStatus,
    Report,
    ReportStatus,
    TaskType,
)


def test_dashboard_http_routes():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False}, poolclass=StaticPool,
        execution_options={"schema_translate_map": {"auth": None}},
    )
    Base.metadata.create_all(engine)
    db_session = Session(engine)
    owner_id, other_id = uuid4(), uuid4()
    db_session.add_all([Profile(id=owner_id), Profile(id=other_id)])
    db_session.flush()
    report = Report(
        user_id=owner_id, company_name="Infosys", reporting_period="FY2025",
        original_filename="report.pdf", storage_path="test/dashboard.pdf", file_size=100,
        status=ReportStatus.COMPLETED,
    )
    pending = Report(
        user_id=owner_id, company_name="TCS", reporting_period="FY2026",
        original_filename="pending.pdf", storage_path="test/pending.pdf", file_size=100,
        status=ReportStatus.PENDING,
    )
    failed = Report(
        user_id=owner_id, company_name="Failed", reporting_period="FY2024",
        original_filename="failed.pdf", storage_path="test/failed.pdf", file_size=100,
        status=ReportStatus.FAILED,
    )
    deleted = Report(
        user_id=owner_id, company_name="Deleted", reporting_period="FY2024",
        original_filename="deleted.pdf", storage_path="test/deleted.pdf", file_size=100,
        deleted_at=datetime.now(UTC),
    )
    db_session.add_all([report, pending, failed, deleted])
    db_session.flush()
    snapshot = {
        "profile": "it_services_v1",
        "overview": {"company_name": "Infosys", "financial_year": "2025", "scope": "consolidated", "analysis_outcome": "partial"},
        "health": {"overall_score": "90.26", "grade": "Strong", "status": "available", "methodology_version": "it_services_v1"},
        "history": [{"reporting_period": "2025", "period_end": "2025-03-31", "revenue": {"value": "0", "currency": "INR"}}],
        "risk_assessments": [{"rule_id": "debt_stress", "state": "not_assessed", "severity": "Medium", "reason": "missing_input"}],
        "risk_assessment_availability": "partial", "risk_assessment_counts": {"not_assessed": 1},
    }
    job = ProcessingJob(
        report_id=report.id, task_type=TaskType.PDF_EXTRACTION,
        status=ProcessingJobStatus.SUCCEEDED, analysis_snapshot=snapshot,
        completed_at=datetime.now(UTC),
    )
    db_session.add(job)
    db_session.commit()

    current_user = {"id": owner_id}
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(str(current_user["id"]), None)
    app.dependency_overrides[limit_by_ip] = lambda: None
    app.dependency_overrides[limit_by_authenticated_user] = lambda: None
    try:
        client = TestClient(app)
        base = f"/api/v1/dashboard/reports/{report.id}"
        for suffix, field in (
            ("summary", "health"), ("indicators", "indicators"),
            ("statements", "statements"), ("ratios", "ratios"),
            ("trends", "trends"), ("risks", "risks"), ("evidence", "evidence"),
        ):
            response = client.get(f"{base}/{suffix}")
            assert response.status_code == 200, response.text
            body = response.json()
            assert field in body
            assert body["processing_attempt_id"] == str(job.id)
            assert "diagnostics" not in body
        assert client.get(f"{base}/indicators").json()["indicators"]["revenue"]["latest"]["value"] == "0"
        assert client.get(f"{base}/risks").json()["risks"]["assessments"][0]["state"] == "not_assessed"
        assert client.get(f"{base}/summary?attempt_id={uuid4()}").status_code == 404
        assert client.get(f"/api/v1/dashboard/reports/{pending.id}/summary?attempt_id={job.id}").status_code == 404
        assert client.get(f"{base}/summary?attempt_id=bad").status_code == 422
        assert client.get("/api/v1/dashboard/reports/bad/summary").status_code == 422
        assert client.get(f"/api/v1/dashboard/reports/{deleted.id}/summary").status_code == 404
        assert client.get(f"/api/v1/dashboard/reports/{pending.id}/summary").json()["availability"] == "unavailable"
        assert client.get(f"/api/v1/dashboard/reports/{failed.id}/summary").json()["overview"]["analysis_outcome"] == "processing_failed"
        recent = client.get("/api/v1/dashboard/recent-reports?limit=1&offset=0").json()
        assert recent["total"] == 3 and recent["has_more"]
        overview = client.get("/api/v1/reports/overview").json()
        assert overview["counts"] == {
            "uploaded": 0, "pending": 1, "processing": 0, "completed": 1, "failed": 1,
        }
        assert overview["max_pdf_size_bytes"] > 0
        listing = "/api/v1/dashboard/recent-reports"
        match = client.get(listing, params={"search": "INFo", "status": "completed"}).json()
        assert [row["report_id"] for row in match["items"]] == [str(report.id)]
        assert client.get(listing, params={"search": "FY2025", "status": "failed"}).json()["total"] == 0
        assert client.get(listing, params={"search": "%"}).json()["total"] == 0
        assert client.get("/api/v1/dashboard/recent-reports?limit=0").status_code == 422
        current_user["id"] = other_id
        assert sum(client.get("/api/v1/reports/overview").json()["counts"].values()) == 0
        assert client.get(f"{base}/summary").status_code == 404
        assert client.get("/api/v1/dashboard/recent-reports").json()["total"] == 0
        del app.dependency_overrides[get_current_user]
        assert client.get("/api/v1/reports/overview").status_code == 401
        assert client.get(f"{base}/summary").status_code == 401
        assert client.get("/api/v1/dashboard/recent-reports").status_code == 401
    finally:
        app.dependency_overrides.clear()
        db_session.close()
        engine.dispose()


def test_dashboard_openapi_and_authentication():
    paths = app.openapi()["paths"]
    assert "/api/v1/dashboard/recent-reports" in paths
    for suffix in ("summary", "indicators", "statements", "ratios", "trends", "risks", "evidence"):
        path = f"/api/v1/dashboard/reports/{{report_id}}/{suffix}"
        assert "get" in paths[path]
        assert "200" in paths[path]["get"]["responses"]
