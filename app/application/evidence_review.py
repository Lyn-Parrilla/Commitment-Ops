"""Assess submitted evidence and record the staff decision separately.

The agent retrieves evidence through the same authorized download used by
staff. It may recommend. It cannot accept evidence, reject evidence, or
complete the requirement.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from app.application.evidence_assessment import (
    EvidenceAssessmentError,
    EvidenceAssessor,
    RequirementBrief,
    unsupported_finding,
)
from app.application.exceptions import RequirementNotFoundError, ResourceNotFoundError, WorkflowNotFoundError
from app.application.submissions import SubmissionService
from app.domain.document_text import extract_document_text
from app.domain.enums import ReviewStatus
from app.domain.evidence_review import (
    CONFIDENCE_MEANING,
    AssessmentNarrative,
    AssessmentRecommendation,
    AssessmentStatus,
    DecisionBasis,
    ExtractedEvidence,
    RequirementFinding,
    StaffOutcome,
    StaffReviewAction,
    derive_recommendation,
    ground_finding,
    require_manual_decision,
    require_staff_decision,
)
from app.domain.exceptions import DomainValidationError, InvalidTransitionError
from app.domain.models import Requirement
from app.persistence.evidence_review import (
    EvidenceReviewRepository,
    StoredAssessment,
    StoredDecision,
)
from app.persistence.exceptions import PersistenceError
from app.persistence.repository import WorkflowRepository

_READABLE = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/csv",
}


@dataclass(frozen=True)
class EvidenceReviewHistory:
    assessments: tuple[StoredAssessment, ...]
    decisions: tuple[StoredDecision, ...]
    confidence_meaning: str = CONFIDENCE_MEANING


class EvidenceReviewService:
    def __init__(
        self,
        workflows: WorkflowRepository,
        submissions: SubmissionService,
        reviews: EvidenceReviewRepository,
        assessor: EvidenceAssessor,
        *,
        organization_id: UUID,
        user_id: UUID,
        actor_reference: str | None,
    ) -> None:
        self._workflows = workflows
        self._submissions = submissions
        self._reviews = reviews
        self._assessor = assessor
        self._organization_id = organization_id
        self._user_id = user_id
        self._actor_reference = actor_reference

    def history(
        self,
        workflow_id: UUID,
        requirement_id: UUID,
    ) -> EvidenceReviewHistory:
        self._requirement(workflow_id, requirement_id)
        self._reviews.recover_expired(
            organization_id=self._organization_id,
            user_id=self._user_id,
            requirement_id=requirement_id,
            actor_reference=self._actor_reference,
        )
        assessments, decisions = self._reviews.list_for_requirement(
            organization_id=self._organization_id,
            user_id=self._user_id,
            requirement_id=requirement_id,
        )
        return EvidenceReviewHistory(
            assessments=tuple(
                item for item in assessments if item.workflow_id == workflow_id
            ),
            decisions=tuple(
                item for item in decisions if item.requirement_id == requirement_id
            ),
        )

    def assess(
        self,
        workflow_id: UUID,
        requirement_id: UUID,
        evidence_id: UUID,
    ) -> StoredAssessment:
        requirement = self._requirement(workflow_id, requirement_id)
        if requirement.review_status != ReviewStatus.APPROVED:
            raise InvalidTransitionError(
                "evidence can be assessed only against an approved requirement"
            )
        evidence = next((item for item in requirement.evidence if item.id == evidence_id), None)
        if evidence is None:
            raise ResourceNotFoundError("evidence was not found")
        brief = RequirementBrief(
            id=requirement.id,
            title=requirement.title,
            description=requirement.description,
            evidence_expectation=requirement.evidence_expectation,
        )
        extracted, file_id, checksum, failure = self._extract(
            workflow_id,
            requirement,
            evidence_id,
            evidence.description,
            evidence.reference,
        )
        try:
            pending = self._reviews.start_assessment(
                StoredAssessment(
                    id=uuid4(),
                    organization_id=self._organization_id,
                    workflow_id=workflow_id,
                    requirement_id=requirement_id,
                    evidence_id=evidence_id,
                    evidence_file_id=file_id,
                    evidence_checksum=checksum,
                    revision=1,
                    status=AssessmentStatus.PENDING,
                    recommendation=None,
                    findings=None,
                    narrative=None,
                    model_provider=self._assessor.provider,
                    model_name=self._assessor.model_name,
                    failure_code=None,
                    extraction_note=extracted.note,
                    initiated_by_user_id=self._user_id,
                    initiated_at=datetime.now(UTC),
                    completed_at=None,
                    lease_token=None,
                    lease_expires_at=None,
                ),
                user_id=self._user_id,
                actor_reference=self._actor_reference,
            )
        except PersistenceError as exc:
            if "already pending" in str(exc) or "could not be started" in str(exc):
                raise InvalidTransitionError(
                    "an assessment is already in progress for this evidence"
                ) from exc
            raise
        try:
            finished = self._finish(pending, brief, extracted, failure)
            self._reviews.finish_assessment(
                finished,
                user_id=self._user_id,
                actor_reference=self._actor_reference,
            )
        except PersistenceError as exc:
            self._reviews.fail_owned_assessment(
                pending,
                user_id=self._user_id,
                actor_reference=self._actor_reference,
                failure_code="assessment_persist_failed",
            )
            if "lease is no longer owned" in str(exc):
                raise InvalidTransitionError(
                    "this assessment attempt is no longer owned by the current worker"
                ) from exc
            raise
        return finished

    def decide(
        self,
        workflow_id: UUID,
        requirement_id: UUID,
        evidence_id: UUID,
        *,
        action: StaffReviewAction,
        explanation: str | None,
        outcome: StaffOutcome | None,
    ) -> StoredDecision:
        requirement = self._requirement(workflow_id, requirement_id)
        if not any(item.id == evidence_id for item in requirement.evidence):
            raise ResourceNotFoundError("evidence was not found")
        history = self.history(workflow_id, requirement_id)
        assessments = [
            item for item in history.assessments if item.evidence_id == evidence_id
        ]
        assessment = assessments[-1] if assessments else None
        if action == StaffReviewAction.MANUAL:
            return self._manual_decision(
                workflow_id,
                requirement_id,
                evidence_id,
                assessment,
                history.decisions,
                explanation=explanation,
                outcome=outcome,
            )
        if assessment is None:
            raise InvalidTransitionError("evidence has no assessment to decide")
        decided = any(item.assessment_id == assessment.id for item in history.decisions)
        staff_outcome, cleaned = require_staff_decision(
            action=action,
            assessment_status=assessment.status,
            recommendation=assessment.recommendation,
            explanation=explanation,
            outcome=outcome,
            already_decided=decided,
        )
        decision = StoredDecision(
            id=uuid4(),
            assessment_id=assessment.id,
            evidence_id=evidence_id,
            requirement_id=requirement_id,
            basis=DecisionBasis.ASSESSMENT,
            action=action,
            outcome=staff_outcome,
            explanation=cleaned,
            original_recommendation=(
                None if assessment.recommendation is None else assessment.recommendation.value
            ),
            reviewer_user_id=self._user_id,
            decided_at=datetime.now(UTC),
        )
        try:
            self._reviews.save_decision(
                decision,
                organization_id=self._organization_id,
                workflow_id=workflow_id,
                user_id=self._user_id,
                actor_reference=self._actor_reference,
            )
        except PersistenceError as exc:
            if "already has a staff decision" in str(exc):
                raise InvalidTransitionError(
                    "this assessment already has a staff decision"
                ) from exc
            raise
        return decision

    def _manual_decision(
        self,
        workflow_id: UUID,
        requirement_id: UUID,
        evidence_id: UUID,
        assessment: StoredAssessment | None,
        decisions: tuple[StoredDecision, ...],
        *,
        explanation: str | None,
        outcome: StaffOutcome | None,
    ) -> StoredDecision:
        pending = assessment is not None and assessment.status == AssessmentStatus.PENDING
        already = any(
            item.evidence_id == evidence_id
            and (
                item.assessment_id is None
                or (assessment is not None and item.assessment_id == assessment.id)
            )
            for item in decisions
        )
        staff_outcome, cleaned = require_manual_decision(
            explanation=explanation,
            outcome=outcome,
            assessment_pending=pending,
            already_decided=already,
        )
        decision = StoredDecision(
            id=uuid4(),
            assessment_id=None if assessment is None else assessment.id,
            evidence_id=evidence_id,
            requirement_id=requirement_id,
            basis=DecisionBasis.MANUAL,
            action=StaffReviewAction.MANUAL,
            outcome=staff_outcome,
            explanation=cleaned,
            original_recommendation=(
                None
                if assessment is None or assessment.recommendation is None
                else assessment.recommendation.value
            ),
            reviewer_user_id=self._user_id,
            decided_at=datetime.now(UTC),
        )
        try:
            self._reviews.save_decision(
                decision,
                organization_id=self._organization_id,
                workflow_id=workflow_id,
                user_id=self._user_id,
                actor_reference=self._actor_reference,
            )
        except PersistenceError as exc:
            if "already has a staff decision" in str(exc):
                raise InvalidTransitionError(
                    "this evidence already has a staff decision"
                ) from exc
            raise
        return decision

    def _finish(
        self,
        pending: StoredAssessment,
        brief: RequirementBrief,
        extracted: ExtractedEvidence,
        failure: str | None,
    ) -> StoredAssessment:
        completed_at = datetime.now(UTC)
        if failure is not None:
            finding = unsupported_finding(brief, _failure_text(failure))
            return _replace(
                pending,
                status=AssessmentStatus.FAILED,
                recommendation=AssessmentRecommendation.NEEDS_HUMAN_REVIEW,
                findings=[_finding_payload(finding)],
                narrative=_failure_narrative(failure),
                failure_code=failure,
                completed_at=completed_at,
            )
        try:
            proposal = self._assessor.assess(brief, extracted)
        except EvidenceAssessmentError as exc:
            finding = unsupported_finding(brief, _failure_text(exc.code))
            return _replace(
                pending,
                status=AssessmentStatus.FAILED,
                recommendation=AssessmentRecommendation.NEEDS_HUMAN_REVIEW,
                findings=[_finding_payload(finding)],
                narrative=_failure_narrative(exc.code),
                failure_code=exc.code,
                completed_at=completed_at,
            )
        grounded = tuple(ground_finding(finding, extracted) for finding in proposal.findings)
        recommendation = derive_recommendation(
            grounded,
            truncated=extracted.truncated,
            contradictory=proposal.contradictory,
        )
        narrative = proposal.narrative
        if proposal.model_recommendation and proposal.model_recommendation != recommendation.value:
            narrative = AssessmentNarrative(
                satisfied=narrative.satisfied,
                partially_satisfied=narrative.partially_satisfied,
                unmet=narrative.unmet,
                missing_documentation=narrative.missing_documentation,
                recommendation_reason=(
                    f"{narrative.recommendation_reason} The stored recommendation "
                    "was derived from the grounded findings."
                ),
                reviewer_should_examine=narrative.reviewer_should_examine,
            )
        return _replace(
            pending,
            status=AssessmentStatus.COMPLETED,
            recommendation=recommendation,
            findings=[_finding_payload(finding) for finding in grounded],
            narrative={
                "satisfied": narrative.satisfied,
                "partially_satisfied": narrative.partially_satisfied,
                "unmet": narrative.unmet,
                "missing_documentation": narrative.missing_documentation,
                "recommendation_reason": narrative.recommendation_reason,
                "reviewer_should_examine": narrative.reviewer_should_examine,
                "model_recommendation": proposal.model_recommendation,
            },
            failure_code=None,
            completed_at=completed_at,
        )

    def _extract(
        self,
        workflow_id: UUID,
        requirement: Requirement,
        evidence_id: UUID,
        description: str,
        reference: str | None,
    ) -> tuple[ExtractedEvidence, UUID | None, str, str | None]:
        evidence = next(item for item in requirement.evidence if item.id == evidence_id)
        if evidence.file is None:
            text = "\n".join(part for part in (description, reference or "") if part)
            checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
            extracted = ExtractedEvidence(
                pages=((1, text),) if text.strip() else (),
                truncated=False,
                location_available=False,
                note="This evidence has no file. Page location is unavailable.",
            )
            if not extracted.has_text:
                return extracted, None, checksum, "no_extractable_text"
            return extracted, None, checksum, None
        located = self._submissions.download_evidence_file(
            workflow_id,
            requirement.id,
            evidence_id,
        )
        if located.media_type == "text/csv":
            try:
                text = located.content.decode("utf-8")
            except UnicodeDecodeError:
                return (
                    ExtractedEvidence((), False, False, "The CSV file is not readable text."),
                    located.file_id,
                    located.checksum_sha256,
                    "no_extractable_text",
                )
            extracted = ExtractedEvidence(
                pages=((1, text),),
                truncated=False,
                location_available=False,
                note="CSV text was read without page locations.",
            )
            if not extracted.has_text:
                return extracted, located.file_id, located.checksum_sha256, "no_extractable_text"
            return extracted, located.file_id, located.checksum_sha256, None
        if located.media_type not in _READABLE:
            return (
                ExtractedEvidence(
                    (),
                    False,
                    False,
                    "This file type cannot be read by the current extractor.",
                ),
                located.file_id,
                located.checksum_sha256,
                "unsupported_evidence_type",
            )
        try:
            document = extract_document_text(located.media_type, located.content)
        except DomainValidationError:
            return (
                ExtractedEvidence((), False, False, "The file could not be read."),
                located.file_id,
                located.checksum_sha256,
                "no_extractable_text",
            )
        extracted = ExtractedEvidence(
            pages=tuple((page.page, page.text) for page in document.pages),
            truncated=document.truncated,
            location_available=True,
            note=(
                "Extracted text was truncated before assessment."
                if document.truncated
                else "Page text was extracted from the submitted file."
            ),
        )
        if not extracted.has_text:
            return extracted, located.file_id, located.checksum_sha256, "no_extractable_text"
        return extracted, located.file_id, located.checksum_sha256, None

    def _requirement(self, workflow_id: UUID, requirement_id: UUID) -> Requirement:
        workflow = self._workflows.get(
            workflow_id,
            organization_id=self._organization_id,
            user_id=self._user_id,
        )
        if workflow is None:
            raise WorkflowNotFoundError(workflow_id)
        for requirement in workflow.requirements:
            if requirement.id == requirement_id:
                return requirement
        raise RequirementNotFoundError(requirement_id)


def _replace(assessment: StoredAssessment, **changes: object) -> StoredAssessment:
    payload = assessment.__dict__.copy()
    payload.update(changes)
    return StoredAssessment(**payload)


def _finding_payload(finding: RequirementFinding) -> dict:
    return {
        "requirement_id": str(finding.requirement_id),
        "requirement_description": finding.requirement_description,
        "status": finding.status.value,
        "explanation": finding.explanation,
        "references": [
            {
                "page": reference.page,
                "section": reference.section,
                "heading": reference.heading,
                "paragraph": reference.paragraph,
                "excerpt": reference.excerpt,
                "location_note": reference.location_note,
            }
            for reference in finding.references
        ],
        "missing_information": finding.missing_information,
        "uncertainties": finding.uncertainties,
        "confidence": finding.confidence,
        "confidence_meaning": CONFIDENCE_MEANING,
        "uncertain": finding.uncertain,
    }


def _failure_text(code: str) -> str:
    return {
        "no_extractable_text": "The evidence has no readable text to assess.",
        "unsupported_evidence_type": "This file type cannot be assessed from extracted text.",
        "assessment_unavailable": "Evidence assessment is not configured.",
        "assessment_invalid": "The assessment response could not be validated.",
        "assessment_failed": "The assessment could not be completed.",
    }.get(code, "The assessment could not be completed.")


def _failure_narrative(code: str) -> dict:
    text = _failure_text(code)
    return {
        "satisfied": "Nothing was confirmed from this evidence.",
        "partially_satisfied": "Nothing was confirmed from this evidence.",
        "unmet": "The requirement was not assessed from readable evidence.",
        "missing_documentation": text,
        "recommendation_reason": text,
        "reviewer_should_examine": "Review the submitted evidence directly before deciding.",
        "model_recommendation": None,
    }
