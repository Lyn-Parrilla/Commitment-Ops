"""Persist evidence assessments and staff decisions inside the tenant boundary."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.domain.evidence_review import (
    ASSESSMENT_LEASE_SECONDS,
    AssessmentRecommendation,
    AssessmentStatus,
    DecisionBasis,
    StaffOutcome,
    StaffReviewAction,
)
from app.persistence.database import SessionFactory, raise_persistence_failure
from app.persistence.exceptions import PersistenceError
from app.persistence.orm import (
    AuditEventRecord,
    EvidenceAssessmentRecord,
    EvidenceReviewDecisionRecord,
)
from app.persistence.rls import tenant_session


@dataclass(frozen=True)
class StoredAssessment:
    id: UUID
    organization_id: UUID
    workflow_id: UUID
    requirement_id: UUID
    evidence_id: UUID
    evidence_file_id: UUID | None
    evidence_checksum: str
    revision: int
    status: AssessmentStatus
    recommendation: AssessmentRecommendation | None
    findings: list[dict] | None
    narrative: dict | None
    model_provider: str
    model_name: str
    failure_code: str | None
    extraction_note: str | None
    initiated_by_user_id: UUID
    initiated_at: datetime
    completed_at: datetime | None
    lease_token: UUID | None
    lease_expires_at: datetime | None


@dataclass(frozen=True)
class StoredDecision:
    id: UUID
    assessment_id: UUID | None
    evidence_id: UUID
    requirement_id: UUID
    basis: DecisionBasis
    action: StaffReviewAction
    outcome: StaffOutcome
    explanation: str | None
    original_recommendation: str | None
    reviewer_user_id: UUID
    decided_at: datetime


class EvidenceReviewRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    @property
    def session_factory(self) -> SessionFactory:
        return self._session_factory

    def list_for_requirement(
        self,
        *,
        organization_id: UUID,
        user_id: UUID,
        requirement_id: UUID,
    ) -> tuple[list[StoredAssessment], list[StoredDecision]]:
        try:
            with tenant_session(
                self._session_factory,
                write=False,
                user_id=user_id,
                organization_id=organization_id,
            ) as session:
                assessments = session.scalars(
                    select(EvidenceAssessmentRecord)
                    .where(
                        EvidenceAssessmentRecord.organization_id == organization_id,
                        EvidenceAssessmentRecord.requirement_id == requirement_id,
                    )
                    .order_by(
                        EvidenceAssessmentRecord.initiated_at,
                        EvidenceAssessmentRecord.revision,
                    )
                ).all()
                decisions = session.scalars(
                    select(EvidenceReviewDecisionRecord)
                    .where(
                        EvidenceReviewDecisionRecord.organization_id == organization_id,
                        EvidenceReviewDecisionRecord.requirement_id == requirement_id,
                    )
                    .order_by(EvidenceReviewDecisionRecord.decided_at)
                ).all()
                return (
                    [_assessment(record) for record in assessments],
                    [_decision(record) for record in decisions],
                )
        except SQLAlchemyError as exc:
            raise_persistence_failure("evidence review could not be read", exc)

    def start_assessment(
        self,
        assessment: StoredAssessment,
        *,
        user_id: UUID,
        actor_reference: str | None,
    ) -> StoredAssessment:
        try:
            with tenant_session(
                self._session_factory,
                write=True,
                user_id=user_id,
                organization_id=assessment.organization_id,
            ) as session:
                self._expire_pending(
                    session,
                    organization_id=assessment.organization_id,
                    evidence_id=assessment.evidence_id,
                    actor_reference=actor_reference,
                    workflow_id=assessment.workflow_id,
                )
                pending = session.scalar(
                    select(EvidenceAssessmentRecord.id).where(
                        EvidenceAssessmentRecord.evidence_id == assessment.evidence_id,
                        EvidenceAssessmentRecord.status == AssessmentStatus.PENDING.value,
                    )
                )
                if pending is not None:
                    raise PersistenceError("evidence assessment is already pending")
                latest = session.scalar(
                    select(EvidenceAssessmentRecord.revision)
                    .where(EvidenceAssessmentRecord.evidence_id == assessment.evidence_id)
                    .order_by(EvidenceAssessmentRecord.revision.desc())
                )
                revision = 1 if latest is None else int(latest) + 1
                started = datetime.now(UTC)
                stored = StoredAssessment(
                    **{
                        **assessment.__dict__,
                        "revision": revision,
                        "initiated_at": started,
                        "lease_token": uuid4(),
                        "lease_expires_at": started + timedelta(seconds=ASSESSMENT_LEASE_SECONDS),
                    }
                )
                session.add(_assessment_record(stored))
                session.add(
                    _audit(
                        stored.workflow_id,
                        "evidence.assessment_started",
                        stored,
                        actor_reference,
                    )
                )
                session.flush()
                return stored
        except PersistenceError:
            raise
        except IntegrityError as exc:
            raise PersistenceError("evidence assessment could not be started") from exc
        except SQLAlchemyError as exc:
            raise_persistence_failure("evidence assessment could not be started", exc)

    def finish_assessment(
        self,
        assessment: StoredAssessment,
        *,
        user_id: UUID,
        actor_reference: str | None,
        session: Session | None = None,
    ) -> None:
        def write(owned: Session) -> None:
            finished = owned.execute(
                update(EvidenceAssessmentRecord)
                .where(
                    EvidenceAssessmentRecord.id == assessment.id,
                    EvidenceAssessmentRecord.organization_id == assessment.organization_id,
                    EvidenceAssessmentRecord.status == AssessmentStatus.PENDING.value,
                    EvidenceAssessmentRecord.lease_token == assessment.lease_token,
                    EvidenceAssessmentRecord.lease_expires_at > datetime.now(UTC),
                )
                .values(
                    status=assessment.status.value,
                    recommendation=(
                        None
                        if assessment.recommendation is None
                        else assessment.recommendation.value
                    ),
                    findings=assessment.findings,
                    narrative=assessment.narrative,
                    failure_code=assessment.failure_code,
                    extraction_note=assessment.extraction_note,
                    completed_at=assessment.completed_at,
                    lease_token=None,
                    lease_expires_at=None,
                )
            )
            if finished.rowcount != 1:
                raise PersistenceError("evidence assessment lease is no longer owned")
            event = (
                "evidence.assessment_completed"
                if assessment.status == AssessmentStatus.COMPLETED
                else "evidence.assessment_failed"
            )
            owned.add(_audit(assessment.workflow_id, event, assessment, actor_reference))

        if session is not None:
            write(session)
            return
        try:
            with tenant_session(
                self._session_factory,
                write=True,
                user_id=user_id,
                organization_id=assessment.organization_id,
            ) as owned:
                write(owned)
        except PersistenceError:
            raise
        except SQLAlchemyError as exc:
            raise_persistence_failure("evidence assessment could not be saved", exc)

    def save_decision(
        self,
        decision: StoredDecision,
        *,
        organization_id: UUID,
        workflow_id: UUID,
        user_id: UUID,
        actor_reference: str | None,
        session: Session | None = None,
    ) -> None:
        def write(owned: Session) -> None:
            if decision.assessment_id is None:
                existing = owned.scalar(
                    select(EvidenceReviewDecisionRecord.id).where(
                        EvidenceReviewDecisionRecord.evidence_id == decision.evidence_id,
                        EvidenceReviewDecisionRecord.assessment_id.is_(None),
                    )
                )
            else:
                existing = owned.scalar(
                    select(EvidenceReviewDecisionRecord.id).where(
                        EvidenceReviewDecisionRecord.assessment_id == decision.assessment_id
                    )
                )
            if existing is not None:
                raise PersistenceError("this assessment already has a staff decision")
            owned.add(
                EvidenceReviewDecisionRecord(
                    id=decision.id,
                    organization_id=organization_id,
                    workflow_id=workflow_id,
                    requirement_id=decision.requirement_id,
                    evidence_id=decision.evidence_id,
                    assessment_id=decision.assessment_id,
                    basis=decision.basis.value,
                    action=decision.action.value,
                    outcome=decision.outcome.value,
                    explanation=decision.explanation,
                    original_recommendation=decision.original_recommendation,
                    reviewer_user_id=decision.reviewer_user_id,
                    decided_at=decision.decided_at,
                )
            )
            event = {
                StaffReviewAction.ACCEPT: "evidence.accepted",
                StaffReviewAction.REJECT: "evidence.rejected",
                StaffReviewAction.OVERRIDE: "evidence.overridden",
                StaffReviewAction.MANUAL: "evidence.manual_decision",
            }[decision.action]
            owned.add(
                AuditEventRecord(
                    occurred_at=decision.decided_at,
                    entity_type="workflow",
                    entity_id=workflow_id,
                    event_type=event,
                    before_state=None,
                    after_state={
                        "evidence_id": str(decision.evidence_id),
                        "assessment_id": str(decision.assessment_id),
                        "requirement_id": str(decision.requirement_id),
                        "basis": decision.basis.value,
                        "action": decision.action.value,
                        "outcome": decision.outcome.value,
                        "original_recommendation": decision.original_recommendation,
                        "reviewer_user_id": str(decision.reviewer_user_id),
                    },
                    actor_reference=actor_reference,
                    correlation_id=str(decision.id),
                )
            )

        if session is not None:
            write(session)
            return
        try:
            with tenant_session(
                self._session_factory,
                write=True,
                user_id=user_id,
                organization_id=organization_id,
            ) as owned:
                write(owned)
        except PersistenceError:
            raise
        except IntegrityError as exc:
            raise PersistenceError("this assessment already has a staff decision") from exc
        except SQLAlchemyError as exc:
            raise_persistence_failure("evidence decision could not be saved", exc)

    def recover_expired(
        self,
        *,
        organization_id: UUID,
        user_id: UUID,
        requirement_id: UUID,
        actor_reference: str | None,
    ) -> None:
        try:
            with tenant_session(
                self._session_factory,
                write=True,
                user_id=user_id,
                organization_id=organization_id,
            ) as session:
                pending = session.scalars(
                    select(EvidenceAssessmentRecord).where(
                        EvidenceAssessmentRecord.organization_id == organization_id,
                        EvidenceAssessmentRecord.requirement_id == requirement_id,
                        EvidenceAssessmentRecord.status == AssessmentStatus.PENDING.value,
                    )
                ).all()
                for record in pending:
                    self._expire_pending(
                        session,
                        organization_id=organization_id,
                        evidence_id=record.evidence_id,
                        actor_reference=actor_reference,
                        workflow_id=record.workflow_id,
                    )
        except SQLAlchemyError as exc:
            raise_persistence_failure("expired assessment could not be recovered", exc)

    def fail_owned_assessment(
        self,
        assessment: StoredAssessment,
        *,
        user_id: UUID,
        actor_reference: str | None,
        failure_code: str,
    ) -> bool:
        failed = StoredAssessment(
            **{
                **assessment.__dict__,
                "status": AssessmentStatus.FAILED,
                "recommendation": AssessmentRecommendation.NEEDS_HUMAN_REVIEW,
                "failure_code": failure_code,
                "completed_at": datetime.now(UTC),
            }
        )
        try:
            self.finish_assessment(
                failed,
                user_id=user_id,
                actor_reference=actor_reference,
            )
            return True
        except PersistenceError:
            return False

    def _expire_pending(
        self,
        session: Session,
        *,
        organization_id: UUID,
        evidence_id: UUID,
        actor_reference: str | None,
        workflow_id: UUID,
    ) -> None:
        now = datetime.now(UTC)
        expired = session.scalars(
            select(EvidenceAssessmentRecord).where(
                EvidenceAssessmentRecord.organization_id == organization_id,
                EvidenceAssessmentRecord.evidence_id == evidence_id,
                EvidenceAssessmentRecord.status == AssessmentStatus.PENDING.value,
                EvidenceAssessmentRecord.lease_expires_at <= now,
            )
        ).all()
        for record in expired:
            updated = session.execute(
                update(EvidenceAssessmentRecord)
                .where(
                    EvidenceAssessmentRecord.id == record.id,
                    EvidenceAssessmentRecord.organization_id == organization_id,
                    EvidenceAssessmentRecord.status == AssessmentStatus.PENDING.value,
                    EvidenceAssessmentRecord.lease_token == record.lease_token,
                    EvidenceAssessmentRecord.lease_expires_at <= now,
                )
                .values(
                    status=AssessmentStatus.FAILED.value,
                    recommendation=AssessmentRecommendation.NEEDS_HUMAN_REVIEW.value,
                    failure_code="assessment_expired",
                    completed_at=now,
                    lease_token=None,
                    lease_expires_at=None,
                )
            )
            if updated.rowcount != 1:
                continue
            session.add(
                _audit(
                    workflow_id,
                    "evidence.assessment_expired",
                    StoredAssessment(
                        **{
                            **_assessment(record).__dict__,
                            "status": AssessmentStatus.FAILED,
                            "recommendation": AssessmentRecommendation.NEEDS_HUMAN_REVIEW,
                            "failure_code": "assessment_expired",
                            "completed_at": now,
                            "lease_token": None,
                            "lease_expires_at": None,
                        }
                    ),
                    actor_reference,
                )
            )


def new_assessment_id() -> UUID:
    return uuid4()


def _assessment_record(assessment: StoredAssessment) -> EvidenceAssessmentRecord:
    return EvidenceAssessmentRecord(
        id=assessment.id,
        organization_id=assessment.organization_id,
        workflow_id=assessment.workflow_id,
        requirement_id=assessment.requirement_id,
        evidence_id=assessment.evidence_id,
        evidence_file_id=assessment.evidence_file_id,
        evidence_checksum=assessment.evidence_checksum,
        revision=assessment.revision,
        status=assessment.status.value,
        recommendation=(
            None if assessment.recommendation is None else assessment.recommendation.value
        ),
        findings=assessment.findings,
        narrative=assessment.narrative,
        model_provider=assessment.model_provider,
        model_name=assessment.model_name,
        failure_code=assessment.failure_code,
        extraction_note=assessment.extraction_note,
        initiated_by_user_id=assessment.initiated_by_user_id,
        initiated_at=assessment.initiated_at,
        completed_at=assessment.completed_at,
        lease_token=assessment.lease_token,
        lease_expires_at=assessment.lease_expires_at,
    )


def _assessment(record: EvidenceAssessmentRecord) -> StoredAssessment:
    return StoredAssessment(
        id=record.id,
        organization_id=record.organization_id,
        workflow_id=record.workflow_id,
        requirement_id=record.requirement_id,
        evidence_id=record.evidence_id,
        evidence_file_id=record.evidence_file_id,
        evidence_checksum=record.evidence_checksum,
        revision=record.revision,
        status=AssessmentStatus(record.status),
        recommendation=(
            None
            if record.recommendation is None
            else AssessmentRecommendation(record.recommendation)
        ),
        findings=record.findings,
        narrative=record.narrative,
        model_provider=record.model_provider,
        model_name=record.model_name,
        failure_code=record.failure_code,
        extraction_note=record.extraction_note,
        initiated_by_user_id=record.initiated_by_user_id,
        initiated_at=record.initiated_at,
        completed_at=record.completed_at,
        lease_token=record.lease_token,
        lease_expires_at=record.lease_expires_at,
    )


def _decision(record: EvidenceReviewDecisionRecord) -> StoredDecision:
    return StoredDecision(
        id=record.id,
        assessment_id=record.assessment_id,
        evidence_id=record.evidence_id,
        requirement_id=record.requirement_id,
        basis=DecisionBasis(record.basis),
        action=StaffReviewAction(record.action),
        outcome=StaffOutcome(record.outcome),
        explanation=record.explanation,
        original_recommendation=record.original_recommendation,
        reviewer_user_id=record.reviewer_user_id,
        decided_at=record.decided_at,
    )


def _audit(
    workflow_id: UUID,
    event_type: str,
    assessment: StoredAssessment,
    actor_reference: str | None,
) -> AuditEventRecord:
    return AuditEventRecord(
        occurred_at=assessment.completed_at or assessment.initiated_at or datetime.now(UTC),
        entity_type="workflow",
        entity_id=workflow_id,
        event_type=event_type,
        before_state=None,
        after_state={
            "assessment_id": str(assessment.id),
            "evidence_id": str(assessment.evidence_id),
            "requirement_id": str(assessment.requirement_id),
            "revision": assessment.revision,
            "status": assessment.status.value,
            "recommendation": (
                None if assessment.recommendation is None else assessment.recommendation.value
            ),
            "failure_code": assessment.failure_code,
            "evidence_checksum": assessment.evidence_checksum,
        },
        actor_reference=actor_reference,
        correlation_id=str(assessment.id),
    )
