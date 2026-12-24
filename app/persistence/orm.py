"""Relational records for the persisted accountability aggregate."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Float,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    Uuid,
    event,
    text,
    true,
)
from sqlalchemy.schema import DDL
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.domain.assistance import (
    ProposalEventType,
    ProposalState,
    RecommendationType,
)
from app.domain.discovery import (
    DiscoveryClassification,
    DocumentProcessingStatus,
    DocumentType,
    HumanDecision,
)
from app.domain.enums import (
    EvidenceStatus,
    EvidenceType,
    RequirementProvenance,
    RequirementStatus,
    ReviewStatus,
    WorkflowStatus,
    WorkflowType,
)
from app.persistence.database import Base


def _allowed_values(enum_type: type) -> str:
    return ", ".join(f"'{item.value}'" for item in enum_type)


class UTCDateTime(TypeDecorator[datetime]):
    """Store UTC and restore timezone information consistently on SQLite."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(
        self, value: datetime | None, dialect: object
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(UTC)

    def process_result_value(
        self, value: datetime | None, dialect: object
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class PersonRecord(Base):
    __tablename__ = "people"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    role: Mapped[str | None] = mapped_column(String(200))


class OrganizationRecord(Base):
    __tablename__ = "organizations"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(300))
    logo_url: Mapped[str | None] = mapped_column(String(2000))
    primary_color: Mapped[str | None] = mapped_column(String(7))
    accent_color: Mapped[str | None] = mapped_column(String(7))
    favicon_url: Mapped[str | None] = mapped_column(String(2000))


class OrganizationMembershipRecord(Base):
    __tablename__ = "organization_memberships"
    __table_args__ = (
        Index(
            "ix_organization_memberships_user_active",
            "user_id",
            "is_active",
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )


class WorkflowRecord(Base):
    __tablename__ = "workflows"
    __table_args__ = (
        CheckConstraint(
            f"workflow_type IN ({_allowed_values(WorkflowType)})",
            name="ck_workflows_type",
        ),
        CheckConstraint(
            f"status IN ({_allowed_values(WorkflowStatus)})",
            name="ck_workflows_status",
        ),
        Index("ix_workflows_type_status", "workflow_type", "status"),
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_workflows_id_organization_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    workflow_type: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)

    requirements: Mapped[list[RequirementRecord]] = relationship(
        back_populates="workflow",
        order_by="RequirementRecord.id",
    )


class RequirementRecord(Base):
    __tablename__ = "requirements"
    __table_args__ = (
        CheckConstraint(
            f"provenance IN ({_allowed_values(RequirementProvenance)})",
            name="ck_requirements_provenance",
        ),
        CheckConstraint(
            f"status IN ({_allowed_values(RequirementStatus)})",
            name="ck_requirements_status",
        ),
        CheckConstraint(
            f"review_status IN ({_allowed_values(ReviewStatus)})",
            name="ck_requirements_review_status",
        ),
        Index("ix_requirements_workflow_status", "workflow_id", "status"),
        Index("ix_requirements_due_date", "due_date"),
        UniqueConstraint(
            "id",
            "workflow_id",
            name="uq_requirements_id_workflow_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    workflow_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("workflows.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    owner_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "people.id",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=False,
    )
    supervisor_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "people.id",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    evidence_expectation: Mapped[str] = mapped_column(Text, nullable=False)
    provenance: Mapped[str] = mapped_column(String(40), nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date)
    target: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    review_status: Mapped[str] = mapped_column(String(30), nullable=False)
    reviewed_by_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "people.id",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    review_note: Mapped[str | None] = mapped_column(Text)

    workflow: Mapped[WorkflowRecord] = relationship(back_populates="requirements")
    owner: Mapped[PersonRecord] = relationship(foreign_keys=[owner_id])
    supervisor: Mapped[PersonRecord | None] = relationship(
        foreign_keys=[supervisor_id]
    )
    reviewed_by: Mapped[PersonRecord | None] = relationship(
        foreign_keys=[reviewed_by_id]
    )
    evidence: Mapped[list[EvidenceRecord]] = relationship(
        back_populates="requirement",
        order_by="EvidenceRecord.id",
    )


class EvidenceRecord(Base):
    __tablename__ = "evidence"
    __table_args__ = (
        CheckConstraint(
            f"evidence_type IN ({_allowed_values(EvidenceType)})",
            name="ck_evidence_type",
        ),
        CheckConstraint(
            f"status IN ({_allowed_values(EvidenceStatus)})",
            name="ck_evidence_status",
        ),
        CheckConstraint(
            "(identity_verified = true AND submitted_by_id IS NOT NULL) "
            "OR (identity_verified = false AND submitted_by_id IS NULL)",
            name="ck_evidence_submitter_identity",
        ),
        Index("ix_evidence_requirement", "requirement_id"),
        UniqueConstraint(
            "id",
            "requirement_id",
            name="uq_evidence_id_requirement_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    requirement_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("requirements.id", ondelete="RESTRICT"),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(30), nullable=False)
    submitted_by_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "people.id",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    submitted_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    submitter_name: Mapped[str | None] = mapped_column(String(200))
    identity_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )

    requirement: Mapped[RequirementRecord] = relationship(
        back_populates="evidence"
    )
    submitted_by: Mapped[PersonRecord | None] = relationship(
        foreign_keys=[submitted_by_id]
    )
    stored_file: Mapped[EvidenceFileRecord | None] = relationship(
        back_populates="evidence",
        uselist=False,
    )


_STORAGE_KEY_CHECK = (
    "length(storage_key) = 106 "
    "AND storage_key NOT LIKE '%..%' "
    "AND storage_key NOT LIKE '/%'"
)


class EvidenceFileRecord(Base):
    """Private file metadata. Bytes live in object storage, not in this row."""

    __tablename__ = "evidence_files"
    __table_args__ = (
        UniqueConstraint("evidence_id", name="uq_evidence_files_evidence_id"),
        UniqueConstraint("storage_key", name="uq_evidence_files_storage_key"),
        UniqueConstraint(
            "id",
            "evidence_id",
            name="uq_evidence_files_id_evidence_id",
        ),
        CheckConstraint(
            "byte_size >= 1 AND byte_size <= 10485760",
            name="ck_evidence_files_byte_size",
        ),
        CheckConstraint(
            "length(checksum_sha256) = 64",
            name="ck_evidence_files_checksum",
        ),
        CheckConstraint(
            "scan_status = 'unscanned'",
            name="ck_evidence_files_scan_status",
        ),
        CheckConstraint(
            "length(original_filename) BETWEEN 1 AND 200",
            name="ck_evidence_files_filename",
        ),
        CheckConstraint(_STORAGE_KEY_CHECK, name="ck_evidence_files_storage_key"),
        Index("ix_evidence_files_organization", "organization_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    evidence_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "evidence.id",
            name="fk_evidence_files_evidence_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "organizations.id",
            name="fk_evidence_files_organization_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        deferred=True,
    )
    original_filename: Mapped[str] = mapped_column(String(200), nullable=False)
    media_type: Mapped[str] = mapped_column(String(120), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    scan_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="unscanned",
        server_default=text("'unscanned'"),
    )
    evidence: Mapped[EvidenceRecord] = relationship(back_populates="stored_file")


class EvidenceFileReservationRecord(Base):
    """In-progress upload. Cleanup will not remove its object while it is active."""

    __tablename__ = "evidence_file_reservations"
    __table_args__ = (
        CheckConstraint(
            _STORAGE_KEY_CHECK,
            name="ck_evidence_file_reservations_storage_key",
        ),
    )

    storage_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    evidence_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    organization_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    reserved_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class EvidenceStorageCleanupRecord(Base):
    """Exact key whose object delete must be retried. Age alone is not enough."""

    __tablename__ = "evidence_storage_cleanup"
    __table_args__ = (
        CheckConstraint(
            _STORAGE_KEY_CHECK,
            name="ck_evidence_storage_cleanup_storage_key",
        ),
    )

    storage_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    claim_token: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)


class SubmissionLinkRecord(Base):
    """Revocable hashed credential for one requirement's public submissions."""

    __tablename__ = "submission_links"
    __table_args__ = (
        CheckConstraint(
            "length(token_hash) = 64",
            name="ck_submission_links_token_hash",
        ),
        CheckConstraint(
            "use_count >= 0",
            name="ck_submission_links_use_count",
        ),
        CheckConstraint(
            "max_uses >= 1",
            name="ck_submission_links_max_uses",
        ),
        CheckConstraint(
            "use_count <= max_uses",
            name="ck_submission_links_use_limit",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "organization_id"],
            ["workflows.id", "workflows.organization_id"],
            name="fk_submission_links_workflow_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["requirement_id", "workflow_id"],
            ["requirements.id", "requirements.workflow_id"],
            name="fk_submission_links_requirement_workflow",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "token_hash",
            name="uq_submission_links_token_hash",
        ),
        Index(
            "ix_submission_links_requirement",
            "organization_id",
            "workflow_id",
            "requirement_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "organizations.id",
            name="fk_submission_links_organization_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    workflow_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    requirement_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False)
    use_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


event.listen(
    SubmissionLinkRecord.__table__,
    "after_create",
    DDL(
        """
        CREATE TRIGGER submission_links_keep_revocation
        BEFORE UPDATE ON submission_links
        FOR EACH ROW
        WHEN OLD.revoked_at IS NOT NULL
         AND NEW.revoked_at IS NOT OLD.revoked_at
        BEGIN
            SELECT RAISE(ABORT, 'submission link revocation is permanent');
        END
        """
    ).execute_if(dialect="sqlite"),
)


class AuditEventRecord(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint(
            "length(actor_reference) <= 255",
            name="ck_audit_actor_reference_length",
        ),
        CheckConstraint(
            "length(correlation_id) <= 255",
            name="ck_audit_correlation_id_length",
        ),
        Index(
            "ix_audit_entity_history",
            "entity_type",
            "entity_id",
            "occurred_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    before_state: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    after_state: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    actor_reference: Mapped[str | None] = mapped_column(String(255))
    correlation_id: Mapped[str | None] = mapped_column(String(255))


class RequirementCandidateRecord(Base):
    __tablename__ = "requirement_candidates"
    __table_args__ = (
        CheckConstraint(
            f"provenance IN ({_allowed_values(RequirementProvenance)})",
            name="ck_requirement_candidates_provenance",
        ),
        CheckConstraint(
            f"classification IN ({_allowed_values(DiscoveryClassification)})",
            name="ck_requirement_candidates_classification",
        ),
        CheckConstraint(
            f"review_status IN ({_allowed_values(ReviewStatus)})",
            name="ck_requirement_candidates_review_status",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_requirement_candidates_id_organization_id",
        ),
        Index("ix_requirement_candidates_organization_id", "organization_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "organizations.id",
            name="fk_requirement_candidates_organization_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    provenance: Mapped[str] = mapped_column(String(40), nullable=False)
    classification: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str | None] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)
    due_date: Mapped[date | None] = mapped_column(Date)
    target: Mapped[str | None] = mapped_column(String(500))
    evidence_expectation: Mapped[str | None] = mapped_column(Text)
    owner_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    supervisor_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    discovery_reason: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    source_document: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    source_location: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    original_discovery: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    review_status: Mapped[str] = mapped_column(String(30), nullable=False)
    reviewed_by_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    review_note: Mapped[str | None] = mapped_column(Text)


class CandidateReviewDecisionRecord(Base):
    __tablename__ = "candidate_review_decisions"
    __table_args__ = (
        CheckConstraint(
            f"human_decision IN ({_allowed_values(HumanDecision)})",
            name="ck_candidate_review_decisions_human_decision",
        ),
        ForeignKeyConstraint(
            ["candidate_id", "organization_id"],
            ["requirement_candidates.id", "requirement_candidates.organization_id"],
            name="fk_candidate_review_decisions_candidate_organization",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_candidate_review_decisions_id_organization_id",
        ),
        Index(
            "ix_candidate_review_decisions_organization_id",
            "organization_id",
        ),
        Index("ix_candidate_review_decisions_candidate_id", "candidate_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "organizations.id",
            name="fk_candidate_review_decisions_organization_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    candidate_id: Mapped[UUID | None] = mapped_column(Uuid)
    human_decision: Mapped[str] = mapped_column(String(20), nullable=False)
    reviewer_user_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    reviewer_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    decision_reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class LearningSignalRecord(Base):
    __tablename__ = "learning_signals"
    __table_args__ = (
        CheckConstraint(
            "discovery_provenance IS NULL OR discovery_provenance IN "
            f"({_allowed_values(RequirementProvenance)})",
            name="ck_learning_signals_discovery_provenance",
        ),
        ForeignKeyConstraint(
            ["decision_id", "organization_id"],
            [
                "candidate_review_decisions.id",
                "candidate_review_decisions.organization_id",
            ],
            name="fk_learning_signals_decision_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["candidate_id", "organization_id"],
            [
                "requirement_candidates.id",
                "requirement_candidates.organization_id",
            ],
            name="fk_learning_signals_candidate_organization",
            ondelete="RESTRICT",
        ),
        Index("ix_learning_signals_organization_id", "organization_id"),
        Index("ix_learning_signals_candidate_id", "candidate_id"),
        UniqueConstraint("decision_id", name="uq_learning_signals_decision_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "organizations.id",
            name="fk_learning_signals_organization_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    decision_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    candidate_id: Mapped[UUID | None] = mapped_column(Uuid)
    source_document: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    source_location: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    original_discovery: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    reviewed_candidate: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    discovery_provenance: Mapped[str | None] = mapped_column(String(40))
    discovery_reason: Mapped[str | None] = mapped_column(Text)
    original_confidence: Mapped[float | None] = mapped_column(Float)
    resulting_requirement: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class AssistanceProposalRecord(Base):
    __tablename__ = "assistance_proposals"
    __table_args__ = (
        CheckConstraint(
            f"recommendation_type IN ({_allowed_values(RecommendationType)})",
            name="ck_assistance_proposals_recommendation_type",
        ),
        CheckConstraint(
            f"lifecycle_state IN ({_allowed_values(ProposalState)})",
            name="ck_assistance_proposals_lifecycle_state",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "organization_id"],
            ["workflows.id", "workflows.organization_id"],
            name="fk_assistance_proposals_workflow_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["requirement_id", "workflow_id"],
            ["requirements.id", "requirements.workflow_id"],
            name="fk_assistance_proposals_requirement_workflow",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_assistance_proposals_id_organization_id",
        ),
        Index("ix_assistance_proposals_organization_id", "organization_id"),
        Index("ix_assistance_proposals_workflow_id", "workflow_id"),
        Index(
            "uq_assistance_proposals_open_condition",
            "organization_id",
            "workflow_id",
            "requirement_id",
            "recommendation_type",
            unique=True,
            postgresql_where=text(
                "lifecycle_state IN ('proposed', 'approved')"
            ),
            sqlite_where=text(
                "lifecycle_state IN ('proposed', 'approved')"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "organizations.id",
            name="fk_assistance_proposals_organization_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    workflow_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    requirement_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    recommendation_type: Mapped[str] = mapped_column(String(40), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    intended_outcome: Mapped[str] = mapped_column(Text, nullable=False)
    lifecycle_state: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class AssistanceProposalEventRecord(Base):
    __tablename__ = "assistance_proposal_events"
    __table_args__ = (
        CheckConstraint(
            f"event_type IN ({_allowed_values(ProposalEventType)})",
            name="ck_assistance_proposal_events_event_type",
        ),
        ForeignKeyConstraint(
            ["proposal_id", "organization_id"],
            [
                "assistance_proposals.id",
                "assistance_proposals.organization_id",
            ],
            name="fk_assistance_proposal_events_proposal_organization",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "proposal_id",
            "event_type",
            name="uq_assistance_proposal_events_proposal_type",
        ),
        Index(
            "ix_assistance_proposal_events_organization_id",
            "organization_id",
        ),
        Index("ix_assistance_proposal_events_proposal_id", "proposal_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "organizations.id",
            name="fk_assistance_proposal_events_organization_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    proposal_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)
    actor_user_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class SourceDocumentRecord(Base):
    """Private grant or contract file for one workflow. Bytes stay in object storage."""

    __tablename__ = "source_documents"
    __table_args__ = (
        CheckConstraint(
            f"document_type IN ({_allowed_values(DocumentType)})",
            name="ck_source_documents_document_type",
        ),
        CheckConstraint(
            f"processing_status IN ({_allowed_values(DocumentProcessingStatus)})",
            name="ck_source_documents_processing_status",
        ),
        CheckConstraint(
            "byte_size BETWEEN 1 AND 10485760",
            name="ck_source_documents_byte_size",
        ),
        CheckConstraint(
            "length(checksum_sha256) = 64",
            name="ck_source_documents_checksum",
        ),
        CheckConstraint(
            "length(storage_key) = 118 AND storage_key LIKE 'sources/%'",
            name="ck_source_documents_storage_key",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code IN ("
            "'no_extractable_text', 'interpretation_unavailable', "
            "'interpretation_invalid', 'interpretation_failed')",
            name="ck_source_documents_failure_code",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "organization_id"],
            ["workflows.id", "workflows.organization_id"],
            name="fk_source_documents_workflow_organization",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "organization_id",
            "workflow_id",
            "checksum_sha256",
            name="uq_source_documents_workflow_checksum",
        ),
        Index("ix_source_documents_organization_id", "organization_id"),
        Index("ix_source_documents_workflow_id", "workflow_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "organizations.id",
            name="fk_source_documents_organization_id",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    workflow_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    filename: Mapped[str] = mapped_column(String(200), nullable=False)
    media_type: Mapped[str] = mapped_column(String(120), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    document_type: Mapped[str] = mapped_column(String(40), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(118), nullable=False)
    processing_status: Mapped[str] = mapped_column(String(20), nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(40))
    text_truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    extracted_pages: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    uploaded_by_user_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class EvidenceAssessmentRecord(Base):
    """One assessment revision. Later revisions do not rewrite this row's findings."""

    __tablename__ = "evidence_assessments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'completed', 'failed')",
            name="ck_evidence_assessments_status",
        ),
        CheckConstraint(
            "(status = 'pending' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (status <> 'pending')",
            name="ck_evidence_assessments_pending_lease",
        ),
        CheckConstraint(
            "recommendation IS NULL OR recommendation IN ("
            "'accept', 'partially_accept', 'reject', 'needs_human_review')",
            name="ck_evidence_assessments_recommendation",
        ),
        CheckConstraint(
            "revision >= 1",
            name="ck_evidence_assessments_revision",
        ),
        CheckConstraint(
            "length(evidence_checksum) = 64",
            name="ck_evidence_assessments_checksum",
        ),
        UniqueConstraint(
            "evidence_id",
            "revision",
            name="uq_evidence_assessments_evidence_revision",
        ),
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_evidence_assessments_organization_id",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["requirement_id"],
            ["requirements.id"],
            name="fk_evidence_assessments_requirement_id",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["evidence_id"],
            ["evidence.id"],
            name="fk_evidence_assessments_evidence_id",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["requirement_id", "workflow_id"],
            ["requirements.id", "requirements.workflow_id"],
            name="fk_evidence_assessments_requirement_workflow",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "organization_id"],
            ["workflows.id", "workflows.organization_id"],
            name="fk_evidence_assessments_workflow_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["evidence_id", "requirement_id"],
            ["evidence.id", "evidence.requirement_id"],
            name="fk_evidence_assessments_evidence_requirement",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["evidence_file_id", "evidence_id"],
            ["evidence_files.id", "evidence_files.evidence_id"],
            name="fk_evidence_assessments_file_evidence",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id",
            "evidence_id",
            "requirement_id",
            "workflow_id",
            "organization_id",
            name="uq_evidence_assessments_relationship",
        ),
        Index("ix_evidence_assessments_organization", "organization_id"),
        Index("ix_evidence_assessments_evidence", "evidence_id"),
        Index(
            "uq_evidence_assessments_one_pending",
            "evidence_id",
            unique=True,
            sqlite_where=text("status = 'pending'"),
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    workflow_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    requirement_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    evidence_file_id: Mapped[UUID | None] = mapped_column(Uuid)
    evidence_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    recommendation: Mapped[str | None] = mapped_column(String(30))
    findings: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    narrative: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    model_provider: Mapped[str] = mapped_column(String(40), nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(40))
    extraction_note: Mapped[str | None] = mapped_column(Text)
    initiated_by_user_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    initiated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class EvidenceReviewDecisionRecord(Base):
    """Staff decision for one assessment. The original recommendation stays on the assessment."""

    __tablename__ = "evidence_review_decisions"
    __table_args__ = (
        CheckConstraint(
            "action IN ('accept', 'reject', 'override', 'manual')",
            name="ck_evidence_review_decisions_action",
        ),
        CheckConstraint(
            "basis IN ('assessment', 'manual')",
            name="ck_evidence_review_decisions_basis",
        ),
        CheckConstraint(
            "outcome IN ('accepted', 'rejected', 'partially_accepted')",
            name="ck_evidence_review_decisions_outcome",
        ),
        UniqueConstraint(
            "assessment_id",
            name="uq_evidence_review_decisions_assessment",
        ),
        Index(
            "uq_evidence_review_decisions_manual_evidence",
            "evidence_id",
            unique=True,
            sqlite_where=text("assessment_id IS NULL"),
            postgresql_where=text("assessment_id IS NULL"),
        ),
        ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_evidence_review_decisions_organization_id",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["evidence_id"],
            ["evidence.id"],
            name="fk_evidence_review_decisions_evidence_id",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["assessment_id"],
            ["evidence_assessments.id"],
            name="fk_evidence_review_decisions_assessment_id",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [
                "assessment_id",
                "evidence_id",
                "requirement_id",
                "workflow_id",
                "organization_id",
            ],
            [
                "evidence_assessments.id",
                "evidence_assessments.evidence_id",
                "evidence_assessments.requirement_id",
                "evidence_assessments.workflow_id",
                "evidence_assessments.organization_id",
            ],
            name="fk_evidence_review_decisions_assessment_relationship",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["evidence_id", "requirement_id"],
            ["evidence.id", "evidence.requirement_id"],
            name="fk_evidence_review_decisions_evidence_requirement",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["requirement_id", "workflow_id"],
            ["requirements.id", "requirements.workflow_id"],
            name="fk_evidence_review_decisions_requirement_workflow",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "organization_id"],
            ["workflows.id", "workflows.organization_id"],
            name="fk_evidence_review_decisions_workflow_organization",
            ondelete="RESTRICT",
        ),
        Index("ix_evidence_review_decisions_organization", "organization_id"),
        Index("ix_evidence_review_decisions_evidence", "evidence_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    workflow_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    requirement_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    assessment_id: Mapped[UUID | None] = mapped_column(Uuid)
    basis: Mapped[str] = mapped_column(String(20), nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    outcome: Mapped[str] = mapped_column(String(30), nullable=False)
    explanation: Mapped[str | None] = mapped_column(Text)
    original_recommendation: Mapped[str | None] = mapped_column(String(30))
    reviewer_user_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


_ASSESSMENT_IMMUTABLE_SQLITE = DDL(
    """
    CREATE TRIGGER evidence_assessments_immutable
    BEFORE UPDATE ON evidence_assessments
    FOR EACH ROW
    WHEN OLD.status IN ('completed', 'failed')
    BEGIN
        SELECT RAISE(ABORT, 'completed evidence assessment cannot be changed');
    END
    """
)
_ASSESSMENT_IMMUTABLE_POSTGRES = DDL(
    """
    CREATE OR REPLACE FUNCTION evidence_assessments_immutable()
    RETURNS trigger
    LANGUAGE plpgsql
    SET search_path = pg_catalog
    AS $body$
    BEGIN
        IF OLD.status IN ('completed', 'failed') THEN
            RAISE EXCEPTION 'completed evidence assessment cannot be changed';
        END IF;
        RETURN NEW;
    END
    $body$;
    CREATE TRIGGER evidence_assessments_immutable
    BEFORE UPDATE ON evidence_assessments
    FOR EACH ROW
    EXECUTE PROCEDURE evidence_assessments_immutable()
    """
)

event.listen(
    EvidenceAssessmentRecord.__table__,
    "after_create",
    _ASSESSMENT_IMMUTABLE_SQLITE.execute_if(dialect="sqlite"),
)
event.listen(
    EvidenceAssessmentRecord.__table__,
    "after_create",
    _ASSESSMENT_IMMUTABLE_POSTGRES.execute_if(dialect="postgresql"),
)
