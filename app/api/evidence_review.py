"""Staff evidence review: assessment history and the human decision."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import Field

from app.api.dependencies import get_evidence_review_service
from app.api.schemas import APIModel, ErrorResponse
from app.application.evidence_review import EvidenceReviewService
from app.domain.evidence_review import StaffOutcome, StaffReviewAction
from app.persistence.evidence_review import StoredAssessment, StoredDecision

router = APIRouter(prefix="/api/v1", tags=["evidence-review"])
Service = Annotated[EvidenceReviewService, Depends(get_evidence_review_service)]

ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Resource not found"},
    409: {"model": ErrorResponse, "description": "Domain state conflict"},
    422: {"model": ErrorResponse, "description": "Invalid request or domain data"},
    503: {"model": ErrorResponse, "description": "Persistence unavailable"},
}


class AssessmentResponse(APIModel):
    id: UUID
    evidence_id: UUID
    requirement_id: UUID
    evidence_file_id: UUID | None
    evidence_checksum: str
    revision: int
    status: str
    recommendation: str | None
    findings: list[dict] | None
    narrative: dict | None
    model_provider: str
    model_name: str
    failure_code: str | None
    extraction_note: str | None
    initiated_by_user_id: UUID
    initiated_at: datetime
    completed_at: datetime | None
    lease_expires_at: datetime | None

    @classmethod
    def from_stored(cls, assessment: StoredAssessment) -> AssessmentResponse:
        return cls(
            id=assessment.id,
            evidence_id=assessment.evidence_id,
            requirement_id=assessment.requirement_id,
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
            lease_expires_at=assessment.lease_expires_at,
        )


class DecisionResponse(APIModel):
    id: UUID
    assessment_id: UUID | None
    evidence_id: UUID
    basis: str
    action: str
    outcome: str
    explanation: str | None
    original_recommendation: str | None
    reviewer_user_id: UUID
    decided_at: datetime

    @classmethod
    def from_stored(cls, decision: StoredDecision) -> DecisionResponse:
        return cls(
            id=decision.id,
            assessment_id=decision.assessment_id,
            evidence_id=decision.evidence_id,
            basis=decision.basis.value,
            action=decision.action.value,
            outcome=decision.outcome.value,
            explanation=decision.explanation,
            original_recommendation=decision.original_recommendation,
            reviewer_user_id=decision.reviewer_user_id,
            decided_at=decision.decided_at,
        )


class EvidenceReviewResponse(APIModel):
    confidence_meaning: str
    assessments: list[AssessmentResponse]
    decisions: list[DecisionResponse]


class DecisionRequest(APIModel):
    action: Literal["accept", "reject", "override", "manual"]
    explanation: str | None = Field(default=None, max_length=2000)
    outcome: Literal["accepted", "rejected", "partially_accepted"] | None = None


@router.get(
    "/workflows/{workflow_id}/requirements/{requirement_id}/evidence-review",
    response_model=EvidenceReviewResponse,
    responses=ERROR_RESPONSES,
)
def get_evidence_review(
    workflow_id: UUID,
    requirement_id: UUID,
    service: Service,
) -> EvidenceReviewResponse:
    history = service.history(workflow_id, requirement_id)
    return EvidenceReviewResponse(
        confidence_meaning=history.confidence_meaning,
        assessments=[AssessmentResponse.from_stored(item) for item in history.assessments],
        decisions=[DecisionResponse.from_stored(item) for item in history.decisions],
    )


@router.post(
    "/workflows/{workflow_id}/requirements/{requirement_id}/evidence/{evidence_id}/assessments",
    response_model=AssessmentResponse,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
def assess_evidence(
    workflow_id: UUID,
    requirement_id: UUID,
    evidence_id: UUID,
    service: Service,
) -> AssessmentResponse:
    return AssessmentResponse.from_stored(
        service.assess(workflow_id, requirement_id, evidence_id)
    )


@router.post(
    "/workflows/{workflow_id}/requirements/{requirement_id}/evidence/{evidence_id}/decisions",
    response_model=DecisionResponse,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
def decide_evidence(
    workflow_id: UUID,
    requirement_id: UUID,
    evidence_id: UUID,
    payload: DecisionRequest,
    service: Service,
) -> DecisionResponse:
    return DecisionResponse.from_stored(
        service.decide(
            workflow_id,
            requirement_id,
            evidence_id,
            action=StaffReviewAction(payload.action),
            explanation=payload.explanation,
            outcome=None if payload.outcome is None else StaffOutcome(payload.outcome),
        )
    )
