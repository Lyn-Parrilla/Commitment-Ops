from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.api.auth import JWTVerifier, get_jwt_verifier
from app.api.dependencies import (
    get_assistance_repository,
    get_discovery_repository,
    get_document_interpreter,
    get_evidence_assessor,
    get_evidence_review_repository,
    get_object_storage,
    get_organization_repository,
    get_source_document_repository,
    get_submission_repository,
    get_workflow_repository,
)
from app.config import get_settings
from app.main import create_app
from app.persistence import (
    AssistanceRepository,
    Base,
    DiscoveryRepository,
    Organization,
    OrganizationAdmin,
    OrganizationRepository,
    SessionFactory,
    WorkflowRepository,
    create_database_engine,
    create_session_factory,
)
from app.application.document_interpretation import InterpretedCandidate
from app.domain.document_text import ExtractedPage
from app.persistence.object_storage import FakeObjectStorage
from app.application.evidence_assessment import (
    EvidenceAssessmentError,
    ProposedAssessment,
    RequirementBrief,
)
from app.domain.evidence_review import ExtractedEvidence
from app.persistence.evidence_review import EvidenceReviewRepository
from app.persistence.source_documents import SourceDocumentRepository
from app.persistence.submissions import SubmissionRepository

TEST_ISSUER = "https://auth.example.test/auth/v1"
TEST_AUDIENCE = "authenticated"
TEST_USER_ID = UUID("20000000-0000-0000-0000-000000000001")
TEST_OTHER_USER_ID = UUID("20000000-0000-0000-0000-000000000002")
TEST_ORGANIZATION_ID = UUID("30000000-0000-0000-0000-000000000001")
TEST_OTHER_ORGANIZATION_ID = UUID(
    "30000000-0000-0000-0000-000000000002"
)


class ScriptedInterpreter:
    """Deterministic stand-in. Tests never call a live model."""

    def __init__(self) -> None:
        self.results: list[InterpretedCandidate] = []
        self.pages: list[ExtractedPage] = []
        self.calls = 0
        self.error: Exception | None = None

    def interpret(self, pages) -> list[InterpretedCandidate]:
        self.calls += 1
        self.pages = list(pages)
        if self.error is not None:
            raise self.error
        return list(self.results)


class ScriptedAssessor:
    """Deterministic evidence assessor. Tests never call a live model."""

    provider = "test"
    model_name = "scripted-assessor"

    def __init__(self) -> None:
        self.result: ProposedAssessment | None = None
        self.error: Exception | None = None
        self.calls = 0
        self.evidence_text = ""

    def assess(
        self,
        requirement: RequirementBrief,
        evidence: ExtractedEvidence,
    ) -> ProposedAssessment:
        self.calls += 1
        self.evidence_text = evidence.text
        if self.error is not None:
            raise self.error
        if self.result is None:
            raise EvidenceAssessmentError("assessment_invalid")
        return self.result


class _SigningKey:
    def __init__(self, key: Any) -> None:
        self.key = key


class _StaticJWKClient:
    def __init__(self, public_key: Any) -> None:
        self._signing_key = _SigningKey(public_key)

    def get_signing_key_from_jwt(self, _: str) -> _SigningKey:
        return self._signing_key


@pytest.fixture
def api_session_factory(tmp_path: Path) -> Iterator[SessionFactory]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'api-test.db'}"
    engine = create_database_engine(database_url)
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)
    yield session_factory
    engine.dispose()


@pytest.fixture
def organization_admin(api_session_factory: SessionFactory) -> OrganizationAdmin:
    return OrganizationAdmin(api_session_factory)


@pytest.fixture
def api_repositories(
    api_session_factory: SessionFactory,
    organization_admin: OrganizationAdmin,
) -> tuple[WorkflowRepository, OrganizationRepository]:
    organization_repository = OrganizationRepository(api_session_factory)
    for organization_id, name in (
        (TEST_ORGANIZATION_ID, "Synthetic Organization"),
        (TEST_OTHER_ORGANIZATION_ID, "Other Synthetic Organization"),
    ):
        organization_admin.save(Organization(id=organization_id, name=name))
    organization_admin.set_membership(
        organization_id=TEST_ORGANIZATION_ID,
        user_id=TEST_USER_ID,
        is_active=True,
    )
    organization_admin.set_membership(
        organization_id=TEST_OTHER_ORGANIZATION_ID,
        user_id=TEST_OTHER_USER_ID,
        is_active=True,
    )
    return WorkflowRepository(api_session_factory), organization_repository


@pytest.fixture
def api_repository(
    api_repositories: tuple[WorkflowRepository, OrganizationRepository],
) -> WorkflowRepository:
    return api_repositories[0]


@pytest.fixture(scope="session")
def jwt_private_key() -> Any:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def token_factory(jwt_private_key: Any):
    def make_token(
        *,
        user_id: UUID = TEST_USER_ID,
        email: str = "reviewer@example.test",
        expires_delta: timedelta = timedelta(minutes=10),
        signing_key: Any = jwt_private_key,
        issuer: str = TEST_ISSUER,
        audience: str = TEST_AUDIENCE,
        headers: dict[str, Any] | None = None,
        claims: dict[str, Any] | None = None,
        omit: tuple[str, ...] = (),
    ) -> str:
        now = datetime.now(UTC)
        payload: dict[str, Any] = {
            "sub": str(user_id),
            "email": email,
            "iss": issuer,
            "aud": audience,
            "iat": now,
            "exp": now + expires_delta,
        }
        if claims:
            payload.update(claims)
        for claim in omit:
            payload.pop(claim, None)
        return jwt.encode(
            payload,
            signing_key,
            algorithm="RS256",
            headers=headers,
        )

    return make_token


@pytest.fixture
def api_client(
    api_session_factory: SessionFactory,
    api_repositories: tuple[WorkflowRepository, OrganizationRepository],
    jwt_private_key: Any,
    token_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("ENVIRONMENT", "test")
    get_settings.cache_clear()
    application = create_app()
    workflow_repository, organization_repository = api_repositories
    verifier = JWTVerifier(
        issuer=TEST_ISSUER,
        audience=TEST_AUDIENCE,
        jwks_url="https://auth.example.test/.well-known/jwks.json",
        jwks_client=_StaticJWKClient(jwt_private_key.public_key()),
    )
    application.dependency_overrides[get_workflow_repository] = (
        lambda: workflow_repository
    )
    application.dependency_overrides[get_organization_repository] = (
        lambda: organization_repository
    )
    application.dependency_overrides[get_discovery_repository] = (
        lambda: DiscoveryRepository(api_session_factory)
    )
    application.dependency_overrides[get_assistance_repository] = (
        lambda: AssistanceRepository(api_session_factory)
    )
    evidence_storage = FakeObjectStorage()
    source_storage = FakeObjectStorage()
    interpreter = ScriptedInterpreter()
    assessor = ScriptedAssessor()
    application.dependency_overrides[get_submission_repository] = (
        lambda: SubmissionRepository(api_session_factory, evidence_storage)
    )
    application.dependency_overrides[get_source_document_repository] = (
        lambda: SourceDocumentRepository(api_session_factory)
    )
    application.dependency_overrides[get_object_storage] = lambda: source_storage
    application.dependency_overrides[get_document_interpreter] = lambda: interpreter
    application.dependency_overrides[get_evidence_review_repository] = (
        lambda: EvidenceReviewRepository(api_session_factory)
    )
    application.dependency_overrides[get_evidence_assessor] = lambda: assessor
    application.dependency_overrides[get_jwt_verifier] = lambda: verifier

    with TestClient(application) as client:
        client.headers.update(
            {
                "Authorization": f"Bearer {token_factory()}",
                "X-Organization-ID": str(TEST_ORGANIZATION_ID),
            }
        )
        client.evidence_storage = evidence_storage
        client.source_storage = source_storage
        client.interpreter = interpreter
        client.assessor = assessor
        yield client

    application.dependency_overrides.clear()
    get_settings.cache_clear()
