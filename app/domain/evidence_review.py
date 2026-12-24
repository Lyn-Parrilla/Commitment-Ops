"""Evidence findings, grounded references, and staff decisions.

The model may propose a finding. Application code decides whether a cited
excerpt is actually present in the extracted evidence, and it derives the
recommendation from those findings. A recommendation is not a staff decision
and it does not complete a requirement.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from app.domain.exceptions import DomainValidationError, InvalidTransitionError

ASSESSMENT_LEASE_SECONDS = 120

CONFIDENCE_MEANING = (
    "Confidence is the assessor's stated certainty that this finding matches "
    "the cited evidence, from 0 to 1. It is not a probability that the "
    "deliverable is fulfilled, and it is not a staff decision."
)

_WHITESPACE = re.compile(r"\s+")


class FindingStatus(StrEnum):
    MET = "met"
    PARTIALLY_MET = "partially_met"
    NOT_MET = "not_met"
    INSUFFICIENT_INFORMATION = "insufficient_information"
    NOT_ASSESSABLE = "not_assessable"


class AssessmentRecommendation(StrEnum):
    ACCEPT = "accept"
    PARTIALLY_ACCEPT = "partially_accept"
    REJECT = "reject"
    NEEDS_HUMAN_REVIEW = "needs_human_review"


class AssessmentStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"


class StaffReviewAction(StrEnum):
    ACCEPT = "accept"
    REJECT = "reject"
    OVERRIDE = "override"
    MANUAL = "manual"


class DecisionBasis(StrEnum):
    ASSESSMENT = "assessment"
    MANUAL = "manual"


class StaffOutcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    PARTIALLY_ACCEPTED = "partially_accepted"


@dataclass(frozen=True)
class EvidenceReference:
    page: int | None
    section: str | None
    heading: str | None
    paragraph: str | None
    excerpt: str | None
    location_note: str


@dataclass(frozen=True)
class RequirementFinding:
    requirement_id: UUID
    requirement_description: str
    status: FindingStatus
    explanation: str
    references: tuple[EvidenceReference, ...]
    missing_information: str | None
    uncertainties: str | None
    confidence: float | None
    uncertain: bool


@dataclass(frozen=True)
class AssessmentNarrative:
    satisfied: str
    partially_satisfied: str
    unmet: str
    missing_documentation: str
    recommendation_reason: str
    reviewer_should_examine: str


@dataclass(frozen=True)
class ExtractedEvidence:
    pages: tuple[tuple[int, str], ...]
    truncated: bool
    location_available: bool
    note: str

    @property
    def text(self) -> str:
        return "\n".join(text for _, text in self.pages)

    @property
    def has_text(self) -> bool:
        return any(text.strip() for _, text in self.pages)


def normalize_excerpt(value: str) -> str:
    return _WHITESPACE.sub(" ", value).strip()


def ground_reference(
    reference: EvidenceReference,
    evidence: ExtractedEvidence,
) -> EvidenceReference:
    """Keep a reference only when the extracted evidence actually contains it."""

    excerpt = reference.excerpt.strip() if reference.excerpt else None
    page_text = None
    if reference.page is not None:
        page_text = next(
            (text for number, text in evidence.pages if number == reference.page),
            None,
        )
        if page_text is None:
            return EvidenceReference(
                page=None,
                section=None,
                heading=None,
                paragraph=None,
                excerpt=None,
                location_note=(
                    "The cited page is not in the extracted evidence, so that "
                    "location was discarded."
                ),
            )
    haystack = page_text if page_text is not None else evidence.text
    if excerpt and normalize_excerpt(excerpt) not in normalize_excerpt(haystack):
        return EvidenceReference(
            page=None,
            section=None,
            heading=None,
            paragraph=None,
            excerpt=None,
            location_note=(
                "The cited excerpt is not in the extracted evidence, so that "
                "quotation was discarded."
            ),
        )
    if not evidence.location_available and reference.page is not None:
        return EvidenceReference(
            page=None,
            section=_clean(reference.section),
            heading=_clean(reference.heading),
            paragraph=_clean(reference.paragraph),
            excerpt=excerpt,
            location_note=(
                "Page location is unavailable for this file. The excerpt was "
                "kept only because it appears in the extracted text."
            ),
        )
    if excerpt is None and reference.page is None and not reference.section and not reference.heading:
        return EvidenceReference(
            page=None,
            section=None,
            heading=None,
            paragraph=None,
            excerpt=None,
            location_note=(
                reference.location_note.strip()
                or "Precise location information could not be extracted."
            ),
        )
    return EvidenceReference(
        page=reference.page if evidence.location_available else None,
        section=_clean(reference.section),
        heading=_clean(reference.heading),
        paragraph=_clean(reference.paragraph),
        excerpt=excerpt,
        location_note=(
            "Location taken from the extracted evidence."
            if excerpt or reference.page
            else "Precise location information could not be extracted."
        ),
    )


def ground_finding(
    finding: RequirementFinding,
    evidence: ExtractedEvidence,
) -> RequirementFinding:
    grounded = tuple(ground_reference(reference, evidence) for reference in finding.references)
    supported = any(reference.excerpt for reference in grounded)
    status = finding.status
    uncertain = finding.uncertain
    confidence = finding.confidence
    uncertainties = finding.uncertainties
    if status in {FindingStatus.MET, FindingStatus.PARTIALLY_MET} and not supported:
        status = FindingStatus.INSUFFICIENT_INFORMATION
        uncertain = True
        confidence = None
        note = "A supported finding needs an excerpt that appears in the extracted evidence."
        uncertainties = f"{uncertainties} {note}".strip() if uncertainties else note
    if confidence is not None and not 0 <= confidence <= 1:
        raise DomainValidationError("finding confidence must be between 0 and 1")
    return RequirementFinding(
        requirement_id=finding.requirement_id,
        requirement_description=finding.requirement_description,
        status=status,
        explanation=finding.explanation.strip(),
        references=grounded,
        missing_information=_clean(finding.missing_information),
        uncertainties=_clean(uncertainties),
        confidence=confidence,
        uncertain=uncertain,
    )


def derive_recommendation(
    findings: tuple[RequirementFinding, ...],
    *,
    truncated: bool,
    contradictory: bool,
) -> AssessmentRecommendation:
    """Derive the recommendation from grounded findings. Do not trust model certainty."""

    if not findings or truncated or contradictory:
        return AssessmentRecommendation.NEEDS_HUMAN_REVIEW
    if any(
        finding.uncertain
        or finding.status
        in {FindingStatus.INSUFFICIENT_INFORMATION, FindingStatus.NOT_ASSESSABLE}
        for finding in findings
    ):
        return AssessmentRecommendation.NEEDS_HUMAN_REVIEW
    statuses = {finding.status for finding in findings}
    if statuses == {FindingStatus.MET}:
        return AssessmentRecommendation.ACCEPT
    if statuses == {FindingStatus.NOT_MET}:
        return AssessmentRecommendation.REJECT
    if FindingStatus.MET in statuses or FindingStatus.PARTIALLY_MET in statuses:
        return AssessmentRecommendation.PARTIALLY_ACCEPT
    return AssessmentRecommendation.NEEDS_HUMAN_REVIEW


def require_staff_decision(
    *,
    action: StaffReviewAction,
    assessment_status: AssessmentStatus,
    recommendation: AssessmentRecommendation | None,
    explanation: str | None,
    outcome: StaffOutcome | None,
    already_decided: bool,
) -> tuple[StaffOutcome, str | None]:
    if already_decided:
        raise InvalidTransitionError("this assessment already has a staff decision")
    if action == StaffReviewAction.MANUAL:
        raise InvalidTransitionError("a manual decision is recorded separately")
    if assessment_status != AssessmentStatus.COMPLETED or recommendation is None:
        raise InvalidTransitionError(
            "accept, reject, and override require a completed assessment"
        )
    cleaned = explanation.strip() if explanation and explanation.strip() else None
    if action == StaffReviewAction.REJECT:
        if cleaned is None:
            raise DomainValidationError("rejection requires a reason")
        return StaffOutcome.REJECTED, cleaned
    if action == StaffReviewAction.OVERRIDE:
        if cleaned is None:
            raise DomainValidationError("an override requires an explanation")
        if outcome is None:
            raise DomainValidationError("an override requires a staff outcome")
        return outcome, cleaned
    if recommendation != AssessmentRecommendation.ACCEPT:
        raise InvalidTransitionError(
            "accept is available only when the recommendation is accept; "
            "use an override to record a different decision"
        )
    return StaffOutcome.ACCEPTED, cleaned


def require_manual_decision(
    *,
    explanation: str | None,
    outcome: StaffOutcome | None,
    assessment_pending: bool,
    already_decided: bool,
) -> tuple[StaffOutcome, str]:
    if assessment_pending:
        raise InvalidTransitionError("cannot decide while an assessment is still pending")
    if already_decided:
        raise InvalidTransitionError("this evidence already has a staff decision")
    cleaned = explanation.strip() if explanation and explanation.strip() else None
    if cleaned is None:
        raise DomainValidationError("a manual decision requires an explanation")
    if outcome is None:
        raise DomainValidationError("a manual decision requires a staff outcome")
    return outcome, cleaned


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None
