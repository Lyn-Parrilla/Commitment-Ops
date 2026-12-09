"""Intake commits related rows together and rolls them back together.

These tests use the SQLite API fixtures. They do not open PostgreSQL.
"""

from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.domain.enums import RequirementProvenance
from app.persistence.database import SessionFactory
from app.persistence.discovery_repository import DiscoveryRepository
from app.persistence.exceptions import PersistenceError
from app.persistence.orm import (
    AuditEventRecord,
    LearningSignalRecord,
    RequirementCandidateRecord,
    RequirementRecord,
)
from app.persistence.repository import WorkflowRepository
from tests.api.conftest import TEST_USER_ID
from tests.api.test_source_documents import (
    _attacker_headers,
    _candidate,
    _pdf,
    _upload,
    _workflow,
)


def _titles(session_factory: SessionFactory) -> list[str]:
    with session_factory() as session:
        return list(
            session.scalars(
                text("SELECT title FROM requirement_candidates ORDER BY rowid")
            )
        )


def _prepare_explicit_candidate(
    api_client: TestClient,
) -> tuple[str, str, str]:
    workflow_id = _workflow(api_client)
    uploaded = _upload(
        api_client,
        workflow_id,
        _pdf("The grantee shall submit a quarterly report."),
        "award.pdf",
    )
    assert uploaded.status_code == 201
    document_id = uploaded.json()["document"]["id"]
    api_client.interpreter.results = [
        _candidate("Quarterly report", RequirementProvenance.DOCUMENT_EXPLICIT),
        _candidate("Continuing report", RequirementProvenance.AI_INFERRED),
    ]
    processed = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/process"
    )
    assert processed.status_code == 200
    listed = api_client.get(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates"
    )
    by_title = {item["title"]: item for item in listed.json()}
    explicit = by_title["Quarterly report"]
    revised = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates/{explicit['id']}/revisions",
        json={
            "owner": {"name": "Ada Lovelace", "email": "ada@example.test"},
            "evidence_expectation": "The filed quarterly report",
        },
    )
    assert revised.status_code == 200
    return workflow_id, document_id, explicit["id"]


def _approve(api_client: TestClient, workflow_id: str, document_id: str, candidate_id: str):
    return api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates/{candidate_id}/review",
        json={"action": "approve", "note": "This obligation is explicit."},
    )


def test_approval_commits_the_decision_requirement_and_audit_together(
    api_client: TestClient,
    api_session_factory: SessionFactory,
) -> None:
    workflow_id, document_id, candidate_id = _prepare_explicit_candidate(api_client)
    approved = _approve(api_client, workflow_id, document_id, candidate_id)

    assert approved.status_code == 200
    assert approved.json()["review_status"] == "approved"
    assert approved.json()["reviewed_by"]["id"] == str(TEST_USER_ID)
    workflow = api_client.get(f"/api/v1/workflows/{workflow_id}").json()
    assert [item["title"] for item in workflow["requirements"]] == ["Quarterly report"]
    assert workflow["requirements"][0]["is_authoritative"] is True
    assert workflow["requirements"][0]["provenance"] == "document_explicit"

    with api_session_factory() as session:
        events = list(
            session.scalars(
                select(AuditEventRecord).where(
                    AuditEventRecord.entity_id == UUID(workflow_id)
                )
            )
        )
        signals = list(session.scalars(select(LearningSignalRecord)))
    event_types = {event.event_type for event in events}
    assert "requirement.added" in event_types
    assert "source_document_reviewed" in event_types
    assert len(signals) == 1


def test_workflow_save_failure_rolls_back_the_candidate_approval(
    api_client: TestClient,
    api_session_factory: SessionFactory,
    monkeypatch,
) -> None:
    workflow_id, document_id, candidate_id = _prepare_explicit_candidate(api_client)
    state = {"fail": True}
    original = WorkflowRepository._save_aggregate

    def fail(self, session: Session, workflow, existing) -> None:
        if state["fail"]:
            raise PersistenceError("workflow save failed")
        original(self, session, workflow, existing)

    monkeypatch.setattr(WorkflowRepository, "_save_aggregate", fail)
    failed = _approve(api_client, workflow_id, document_id, candidate_id)
    assert failed.status_code == 503
    assert failed.json()["error"]["code"] == "persistence_unavailable"

    candidate = api_client.get(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates"
    ).json()
    explicit = next(item for item in candidate if item["id"] == candidate_id)
    assert explicit["review_status"] == "pending_review"
    assert api_client.get(f"/api/v1/workflows/{workflow_id}").json()["requirements"] == []
    with api_session_factory() as session:
        assert list(session.scalars(select(LearningSignalRecord))) == []
        reviewed = [
            event.event_type
            for event in session.scalars(select(AuditEventRecord))
        ]
    assert "source_document_reviewed" not in reviewed
    assert "requirement.added" not in reviewed

    state["fail"] = False
    recovered = _approve(api_client, workflow_id, document_id, candidate_id)
    assert recovered.status_code == 200
    assert recovered.json()["review_status"] == "approved"
    titles = [
        item["title"]
        for item in api_client.get(f"/api/v1/workflows/{workflow_id}").json()["requirements"]
    ]
    assert titles == ["Quarterly report"]


def test_audit_failure_rolls_back_the_complete_approval(
    api_client: TestClient,
    api_session_factory: SessionFactory,
    monkeypatch,
) -> None:
    workflow_id, document_id, candidate_id = _prepare_explicit_candidate(api_client)
    original = WorkflowRepository._append_audit_events

    def fail(self, session, workflow, **kwargs) -> None:
        original(self, session, workflow, **kwargs)
        raise PersistenceError("audit write failed")

    monkeypatch.setattr(WorkflowRepository, "_append_audit_events", fail)
    failed = _approve(api_client, workflow_id, document_id, candidate_id)
    assert failed.status_code == 503

    listed = api_client.get(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates"
    ).json()
    explicit = next(item for item in listed if item["id"] == candidate_id)
    assert explicit["review_status"] == "pending_review"
    assert api_client.get(f"/api/v1/workflows/{workflow_id}").json()["requirements"] == []
    with api_session_factory() as session:
        assert list(session.scalars(select(LearningSignalRecord))) == []
        events = [
            event.event_type
            for event in session.scalars(select(AuditEventRecord))
        ]
    assert "requirement.added" not in events
    assert "source_document_reviewed" not in events


def test_rejection_never_creates_a_requirement(
    api_client: TestClient,
    api_session_factory: SessionFactory,
) -> None:
    workflow_id, document_id, _candidate_id = _prepare_explicit_candidate(api_client)
    listed = api_client.get(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates"
    ).json()
    inferred = next(item for item in listed if item["title"] == "Continuing report")
    rejected = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates/{inferred['id']}/review",
        json={"action": "reject", "reason": "Background only."},
    )
    assert rejected.status_code == 200
    assert rejected.json()["review_status"] == "rejected"
    assert api_client.get(f"/api/v1/workflows/{workflow_id}").json()["requirements"] == []
    with api_session_factory() as session:
        requirements = list(session.scalars(select(RequirementRecord)))
    assert requirements == []


def test_other_organization_cannot_approve_a_candidate(
    api_client: TestClient,
    token_factory,
) -> None:
    workflow_id, document_id, candidate_id = _prepare_explicit_candidate(api_client)
    denied = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates/{candidate_id}/review",
        headers=_attacker_headers(token_factory),
        json={"action": "approve", "note": "Taken from the other tenant."},
    )
    assert denied.status_code == 404
    listed = api_client.get(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/candidates"
    ).json()
    explicit = next(item for item in listed if item["id"] == candidate_id)
    assert explicit["review_status"] == "pending_review"
    assert api_client.get(f"/api/v1/workflows/{workflow_id}").json()["requirements"] == []


def test_processing_commits_candidates_together_and_skips_duplicates(
    api_client: TestClient,
    api_session_factory: SessionFactory,
) -> None:
    workflow_id = _workflow(api_client)
    uploaded = _upload(
        api_client,
        workflow_id,
        _pdf("The grantee shall submit a quarterly report."),
        "award.pdf",
    )
    document_id = uploaded.json()["document"]["id"]
    api_client.interpreter.results = [
        _candidate("Quarterly report", RequirementProvenance.DOCUMENT_EXPLICIT),
        _candidate("Continuing report", RequirementProvenance.AI_INFERRED),
        _candidate("Quarterly report", RequirementProvenance.DOCUMENT_EXPLICIT),
    ]
    processed = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/process"
    )
    assert processed.status_code == 200
    assert processed.json()["processing_status"] == "processed"
    assert _titles(api_session_factory) == ["Quarterly report", "Continuing report"]

    again = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/process"
    )
    assert again.status_code == 200
    assert api_client.interpreter.calls == 1
    assert _titles(api_session_factory) == ["Quarterly report", "Continuing report"]

    with api_session_factory() as session:
        stored = list(session.scalars(select(RequirementCandidateRecord)))
    assert {item.provenance for item in stored} == {
        "document_explicit",
        "ai_inferred",
    }
    assert all(
        item.source_document["id"] == document_id
        and item.source_document["processing_status"] == "processed"
        for item in stored
    )


def test_candidate_write_failure_rolls_back_processing_and_retry_does_not_duplicate(
    api_client: TestClient,
    api_session_factory: SessionFactory,
    monkeypatch,
) -> None:
    workflow_id = _workflow(api_client)
    uploaded = _upload(
        api_client,
        workflow_id,
        _pdf("The grantee shall submit a quarterly report."),
        "award.pdf",
    )
    document_id = uploaded.json()["document"]["id"]
    api_client.interpreter.results = [
        _candidate("Quarterly report", RequirementProvenance.DOCUMENT_EXPLICIT),
        _candidate("Continuing report", RequirementProvenance.AI_INFERRED),
    ]
    state = {"calls": 0}
    original = DiscoveryRepository.save_candidate

    def fail_second(self, candidate, **kwargs):
        state["calls"] += 1
        if state["calls"] == 2:
            raise PersistenceError("candidate write failed")
        return original(self, candidate, **kwargs)

    monkeypatch.setattr(DiscoveryRepository, "save_candidate", fail_second)
    failed = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/process"
    )
    assert failed.status_code == 503
    stored = api_client.get(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}"
    ).json()
    assert stored["processing_status"] == "failed"
    assert stored["failure_code"] == "interpretation_failed"
    assert _titles(api_session_factory) == []

    retried = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/process"
    )
    assert retried.status_code == 200
    assert retried.json()["processing_status"] == "processed"
    assert retried.json()["failure_code"] is None
    assert _titles(api_session_factory) == ["Quarterly report", "Continuing report"]

    third = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/process"
    )
    assert third.status_code == 200
    assert api_client.interpreter.calls == 2
    assert _titles(api_session_factory) == ["Quarterly report", "Continuing report"]


def test_interpretation_failure_still_creates_no_candidates(
    api_client: TestClient,
    api_session_factory: SessionFactory,
) -> None:
    from app.application.document_interpretation import DocumentInterpretationError

    workflow_id = _workflow(api_client)
    uploaded = _upload(
        api_client,
        workflow_id,
        _pdf("The grantee shall submit a quarterly report."),
        "award.pdf",
    )
    document_id = uploaded.json()["document"]["id"]
    api_client.interpreter.error = DocumentInterpretationError("interpretation_invalid")
    failed = api_client.post(
        f"/api/v1/workflows/{workflow_id}/source-documents/{document_id}/process"
    )
    assert failed.status_code == 200
    assert failed.json()["processing_status"] == "failed"
    assert failed.json()["failure_code"] == "interpretation_invalid"
    assert _titles(api_session_factory) == []
