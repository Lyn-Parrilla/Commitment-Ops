"""Grounding and recommendation rules stay outside the model."""

from uuid import uuid4

import pytest

from app.domain.evidence_review import (
    AssessmentRecommendation,
    AssessmentStatus,
    EvidenceReference,
    ExtractedEvidence,
    FindingStatus,
    RequirementFinding,
    StaffReviewAction,
    derive_recommendation,
    ground_finding,
    require_staff_decision,
)
from app.domain.exceptions import DomainValidationError, InvalidTransitionError


def _evidence(text: str = "Signed participant records are attached.") -> ExtractedEvidence:
    return ExtractedEvidence(
        pages=((1, text),),
        truncated=False,
        location_available=True,
        note="extracted",
    )


def _finding(status: FindingStatus, excerpt: str | None) -> RequirementFinding:
    return RequirementFinding(
        requirement_id=uuid4(),
        requirement_description="Submit the report.",
        status=status,
        explanation="Compared with the extracted text.",
        references=(
            EvidenceReference(
                page=1,
                section=None,
                heading=None,
                paragraph=None,
                excerpt=excerpt,
                location_note="",
            ),
        ),
        missing_information=None,
        uncertainties=None,
        confidence=0.8,
        uncertain=False,
    )


def test_invented_excerpt_is_discarded_and_a_met_finding_is_downgraded() -> None:
    grounded = ground_finding(
        _finding(FindingStatus.MET, "This sentence was never in the file."),
        _evidence(),
    )

    assert grounded.status == FindingStatus.INSUFFICIENT_INFORMATION
    assert grounded.references[0].excerpt is None
    assert grounded.uncertain is True
    assert "discarded" in grounded.references[0].location_note


def test_excerpt_present_in_extracted_text_is_kept() -> None:
    grounded = ground_finding(
        _finding(FindingStatus.MET, "Signed participant records"),
        _evidence(),
    )

    assert grounded.status == FindingStatus.MET
    assert grounded.references[0].page == 1
    assert grounded.references[0].excerpt == "Signed participant records"


def test_recommendation_is_derived_from_findings() -> None:
    met = _finding(FindingStatus.MET, "Signed participant records")
    partial = _finding(FindingStatus.PARTIALLY_MET, "Signed participant records")
    unmet = _finding(FindingStatus.NOT_MET, None)

    assert derive_recommendation((met,), truncated=False, contradictory=False) == (
        AssessmentRecommendation.ACCEPT
    )
    assert derive_recommendation((partial,), truncated=False, contradictory=False) == (
        AssessmentRecommendation.PARTIALLY_ACCEPT
    )
    assert derive_recommendation((unmet,), truncated=False, contradictory=False) == (
        AssessmentRecommendation.REJECT
    )
    assert derive_recommendation((met,), truncated=False, contradictory=True) == (
        AssessmentRecommendation.NEEDS_HUMAN_REVIEW
    )


def test_rejection_requires_a_reason_and_accept_requires_an_accept_recommendation() -> None:
    with pytest.raises(DomainValidationError, match="reason"):
        require_staff_decision(
            action=StaffReviewAction.REJECT,
            assessment_status=AssessmentStatus.COMPLETED,
            recommendation=AssessmentRecommendation.REJECT,
            explanation=" ",
            outcome=None,
            already_decided=False,
        )
    with pytest.raises(InvalidTransitionError, match="override"):
        require_staff_decision(
            action=StaffReviewAction.ACCEPT,
            assessment_status=AssessmentStatus.COMPLETED,
            recommendation=AssessmentRecommendation.REJECT,
            explanation=None,
            outcome=None,
            already_decided=False,
        )
    with pytest.raises(InvalidTransitionError, match="completed assessment"):
        require_staff_decision(
            action=StaffReviewAction.REJECT,
            assessment_status=AssessmentStatus.FAILED,
            recommendation=AssessmentRecommendation.NEEDS_HUMAN_REVIEW,
            explanation="The file could not be read.",
            outcome=None,
            already_decided=False,
        )
