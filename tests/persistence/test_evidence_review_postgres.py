"""PostgreSQL release checks for evidence-review integrity and recovery."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from tests.persistence.postgres_support import (
    IsolatedPostgresTarget,
    alembic_config,
    explicit_test_database_url,
    isolated_postgres_engine,
)
from tests.persistence.test_rls import _assume_member, _seed

pytestmark = pytest.mark.postgres


@pytest.fixture
def postgres_engine():
    url = explicit_test_database_url()
    if url is None:
        from tests.persistence.postgres_support import SKIP_REASON

        pytest.skip(SKIP_REASON)
    with isolated_postgres_engine(url) as engine:
        yield engine


def test_database_rejects_mismatched_evidence_review_relationships(postgres_engine) -> None:
    rows = _review_rows(postgres_engine)
    with postgres_engine.connect() as connection:
        _reject(
            connection,
            _assessment_insert(),
            {**rows["assessment"], "id": uuid4(), "workflow_id": rows["workflow_a2"]},
        )
        _reject(
            connection,
            _assessment_insert(),
            {**rows["assessment"], "id": uuid4(), "requirement_id": rows["requirement_a2"]},
        )
        _reject(
            connection,
            _assessment_insert(),
            {**rows["assessment"], "id": uuid4(), "evidence_file_id": rows["file_a2"]},
        )
        _reject(
            connection,
            _assessment_insert(),
            {**rows["assessment"], "id": uuid4(), "organization_id": rows["org_b"]},
        )
        assessment_id = uuid4()
        connection.execute(text(_assessment_insert()), {**rows["assessment"], "id": assessment_id})
        connection.commit()
        for field, value in (
            ("evidence_id", rows["evidence_a2"]),
            ("requirement_id", rows["requirement_a2"]),
            ("workflow_id", rows["workflow_a2"]),
            ("organization_id", rows["org_b"]),
        ):
            _reject(
                connection,
                _decision_insert(),
                {
                    **rows["decision"],
                    "id": uuid4(),
                    "assessment_id": assessment_id,
                    field: value,
                },
            )


def test_other_organization_cannot_read_or_write_review_rows(postgres_engine) -> None:
    rows = _review_rows(postgres_engine)
    assessment_id = uuid4()
    with postgres_engine.begin() as connection:
        connection.execute(text(_assessment_insert()), {**rows["assessment"], "id": assessment_id})
        connection.execute(
            text(_decision_insert()),
            {**rows["decision"], "id": uuid4(), "assessment_id": assessment_id},
        )

    with postgres_engine.connect() as connection:
        transaction = connection.begin()
        _assume_member(connection, rows["user_b"], rows["org_b"])
        assert connection.scalar(text("SELECT COUNT(*) FROM evidence_assessments")) == 0
        assert connection.scalar(text("SELECT COUNT(*) FROM evidence_review_decisions")) == 0
        assert connection.scalar(text("SELECT COUNT(*) FROM evidence")) == 1
        with pytest.raises(SQLAlchemyError):
            with connection.begin_nested():
                connection.execute(
                    text(_assessment_insert()),
                    {**rows["assessment"], "id": uuid4(), "revision": 2},
                )
        transaction.rollback()


def test_concurrent_starts_and_decisions_keep_one_authoritative_row(postgres_engine) -> None:
    rows = _review_rows(postgres_engine)

    def start() -> bool:
        with postgres_engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(
                    text(_pending_insert()),
                    {
                        **rows["pending"],
                        "id": uuid4(),
                        "lease_token": uuid4(),
                    },
                )
                transaction.commit()
                return True
            except SQLAlchemyError:
                transaction.rollback()
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        started = list(pool.map(lambda _: start(), range(2)))
    assert started.count(True) == 1
    with postgres_engine.connect() as connection:
        pending = connection.scalar(
            text("SELECT COUNT(*) FROM evidence_assessments WHERE status = 'pending'")
        )
        assessment_id = connection.scalar(
            text("SELECT id FROM evidence_assessments WHERE status = 'pending'")
        )
    assert pending == 1

    def decide() -> bool:
        with postgres_engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(
                    text(_decision_insert()),
                    {**rows["decision"], "id": uuid4(), "assessment_id": assessment_id},
                )
                transaction.commit()
                return True
            except SQLAlchemyError:
                transaction.rollback()
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        decided = list(pool.map(lambda _: decide(), range(2)))
    assert decided.count(True) == 1
    with postgres_engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM evidence_review_decisions")) == 1


def test_expired_lease_recovery_blocks_the_stale_worker(postgres_engine) -> None:
    rows = _review_rows(postgres_engine)
    assessment_id = uuid4()
    lease = uuid4()
    with postgres_engine.begin() as connection:
        connection.execute(
            text(_pending_insert()),
            {
                **rows["pending"],
                "id": assessment_id,
                "lease_token": lease,
                "lease_expires_at": datetime.now(UTC) - timedelta(seconds=1),
            },
        )
        recovered = connection.execute(
            text(
                """
                UPDATE evidence_assessments
                   SET status = 'failed',
                       recommendation = 'needs_human_review',
                       failure_code = 'assessment_expired',
                       completed_at = :now,
                       lease_token = NULL,
                       lease_expires_at = NULL
                 WHERE id = :id
                   AND status = 'pending'
                   AND lease_token = :lease
                   AND lease_expires_at <= :now
                """
            ),
            {"id": assessment_id, "lease": lease, "now": datetime.now(UTC)},
        )
        assert recovered.rowcount == 1
        connection.execute(
            text(_pending_insert()),
            {**rows["pending"], "id": uuid4(), "revision": 2, "lease_token": uuid4()},
        )
        stale = connection.execute(
            text(
                """
                UPDATE evidence_assessments
                   SET status = 'completed',
                       recommendation = 'accept',
                       completed_at = :now,
                       lease_token = NULL,
                       lease_expires_at = NULL
                 WHERE id = :id
                   AND status = 'pending'
                   AND lease_token = :lease
                """
            ),
            {"id": assessment_id, "lease": lease, "now": datetime.now(UTC)},
        )
        assert stale.rowcount == 0
        status = connection.scalar(
            text("SELECT status FROM evidence_assessments WHERE id = :id"),
            {"id": assessment_id},
        )
        recommendation = connection.scalar(
            text("SELECT recommendation FROM evidence_assessments WHERE id = :id"),
            {"id": assessment_id},
        )
    assert status == "failed"
    assert recommendation == "needs_human_review"


def test_failed_result_persistence_does_not_mark_the_assessment_completed(
    postgres_engine,
) -> None:
    rows = _review_rows(postgres_engine)
    assessment_id = uuid4()
    lease = uuid4()
    with postgres_engine.begin() as connection:
        connection.execute(
            text(_pending_insert()),
            {**rows["pending"], "id": assessment_id, "lease_token": lease},
        )
        connection.execute(
            text(
                """
                UPDATE evidence_assessments
                   SET status = 'failed',
                       recommendation = 'needs_human_review',
                       failure_code = 'assessment_persist_failed',
                       completed_at = :now,
                       lease_token = NULL,
                       lease_expires_at = NULL
                 WHERE id = :id
                   AND status = 'pending'
                   AND lease_token = :lease
                """
            ),
            {"id": assessment_id, "lease": lease, "now": datetime.now(UTC)},
        )
        status = connection.execute(
            text(
                "SELECT status, recommendation, failure_code FROM evidence_assessments WHERE id = :id"
            ),
            {"id": assessment_id},
        ).one()
    assert status.status == "failed"
    assert status.recommendation == "needs_human_review"
    assert status.failure_code == "assessment_persist_failed"


def test_application_role_cannot_update_a_finished_assessment(postgres_engine) -> None:
    rows = _review_rows(postgres_engine)
    completed_id = uuid4()
    pending_id = uuid4()
    with postgres_engine.begin() as connection:
        connection.execute(
            text(_assessment_insert()),
            {**rows["assessment"], "id": completed_id},
        )
        connection.execute(
            text(_pending_insert()),
            {
                **rows["pending"],
                "id": pending_id,
                "revision": 2,
                "lease_token": uuid4(),
            },
        )

    with postgres_engine.connect() as connection:
        transaction = connection.begin()
        _assume_member(connection, rows["user_a"], rows["org_a"])
        with pytest.raises(SQLAlchemyError):
            with connection.begin_nested():
                connection.execute(
                    text(
                        "UPDATE evidence_assessments SET recommendation = 'reject' WHERE id = :id"
                    ),
                    {"id": completed_id},
                )
        updated = connection.execute(
            text(
                """
                UPDATE evidence_assessments
                   SET status = 'failed',
                       recommendation = 'needs_human_review',
                       failure_code = 'assessment_failed',
                       completed_at = :now,
                       lease_token = NULL,
                       lease_expires_at = NULL
                 WHERE id = :id AND status = 'pending'
                """
            ),
            {"id": pending_id, "now": datetime.now(UTC)},
        )
        assert updated.rowcount == 1
        transaction.commit()

    with postgres_engine.connect() as connection:
        recommendation = connection.scalar(
            text("SELECT recommendation FROM evidence_assessments WHERE id = :id"),
            {"id": completed_id},
        )
    assert recommendation == "accept"


def test_populated_review_tables_refuse_downgrade_past_the_review_revision(
    postgres_engine,
) -> None:
    rows = _review_rows(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(
            text(_assessment_insert()),
            {**rows["assessment"], "id": uuid4()},
        )
        schema = connection.scalar(text("SELECT current_schema()"))
    url = explicit_test_database_url()
    assert url is not None
    assert isinstance(schema, str)
    target = IsolatedPostgresTarget(url, schema)
    command.downgrade(alembic_config(target), "20261223_14")
    with pytest.raises(Exception, match="refusing to downgrade while evidence assessments"):
        command.downgrade(alembic_config(target), "20261106_13")
    with postgres_engine.connect() as connection:
        version = connection.scalar(text("SELECT version_num FROM alembic_version"))
        remaining = connection.scalar(text("SELECT COUNT(*) FROM evidence_assessments"))
    assert version == "20261223_14"
    assert remaining == 1
    command.upgrade(alembic_config(target), "head")


def _review_rows(engine) -> dict[str, UUID]:
    seeded = _seed(engine)
    workflow_a2 = uuid4()
    requirement_a2 = uuid4()
    evidence_a2 = uuid4()
    file_a = uuid4()
    file_a2 = uuid4()
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO workflows (id, organization_id, name, workflow_type, status)
                VALUES (:id, :organization_id, 'Second workflow', 'general', 'draft')
                """
            ),
            {"id": workflow_a2, "organization_id": seeded["org_a"]},
        )
        connection.execute(
            text(
                """
                INSERT INTO requirements (
                    id, workflow_id, title, description, owner_id,
                    evidence_expectation, provenance, status, review_status
                )
                VALUES (
                    :id, :workflow_id, 'Second requirement', 'Scoped requirement',
                    :owner_id, 'A record', 'user_provided', 'not_started', 'approved'
                )
                """
            ),
            {
                "id": requirement_a2,
                "workflow_id": workflow_a2,
                "owner_id": seeded["user_a"],
            },
        )
        connection.execute(
            text(
                """
                INSERT INTO evidence (
                    id, requirement_id, description, evidence_type,
                    submitted_by_id, submitted_at, status
                )
                VALUES (
                    :id, :requirement_id, 'Second evidence', 'note',
                    :submitted_by_id, :submitted_at, 'submitted'
                )
                """
            ),
            {
                "id": evidence_a2,
                "requirement_id": requirement_a2,
                "submitted_by_id": seeded["user_a"],
                "submitted_at": now,
            },
        )
        for file_id, evidence_id, suffix in (
            (file_a, seeded["evidence_a"], "a"),
            (file_a2, evidence_a2, "c"),
        ):
            connection.execute(
                text(
                    """
                    INSERT INTO evidence_files (
                        id, evidence_id, organization_id, storage_key,
                        original_filename, media_type, byte_size,
                        checksum_sha256, uploaded_at, scan_status
                    )
                    VALUES (
                        :id, :evidence_id, :organization_id, :storage_key,
                        'notes.pdf', 'application/pdf', 24,
                        :checksum, :uploaded_at, 'unscanned'
                    )
                    """
                ),
                {
                    "id": file_id,
                    "evidence_id": evidence_id,
                    "organization_id": seeded["org_a"],
                    "storage_key": f"{seeded['org_a']}/{evidence_id}/{suffix * 32}",
                    "checksum": "b" * 64,
                    "uploaded_at": now,
                },
            )
    assessment = {
        "organization_id": seeded["org_a"],
        "workflow_id": seeded["workflow_a"],
        "requirement_id": seeded["requirement_a"],
        "evidence_id": seeded["evidence_a"],
        "evidence_file_id": file_a,
        "checksum": "d" * 64,
        "revision": 1,
        "user_id": seeded["user_a"],
        "now": now,
    }
    return {
        **seeded,
        "workflow_a2": workflow_a2,
        "requirement_a2": requirement_a2,
        "evidence_a2": evidence_a2,
        "file_a2": file_a2,
        "assessment": assessment,
        "pending": {
            **assessment,
            "lease_expires_at": now + timedelta(seconds=120),
        },
        "decision": {
            "organization_id": seeded["org_a"],
            "workflow_id": seeded["workflow_a"],
            "requirement_id": seeded["requirement_a"],
            "evidence_id": seeded["evidence_a"],
            "user_id": seeded["user_a"],
            "now": now,
        },
    }


def _assessment_insert() -> str:
    return """
        INSERT INTO evidence_assessments (
            id, organization_id, workflow_id, requirement_id, evidence_id,
            evidence_file_id, evidence_checksum, revision, status, recommendation,
            model_provider, model_name, initiated_by_user_id, initiated_at, completed_at
        ) VALUES (
            :id, :organization_id, :workflow_id, :requirement_id, :evidence_id,
            :evidence_file_id, :checksum, :revision, 'completed', 'accept',
            'test', 'probe', :user_id, :now, :now
        )
    """


def _pending_insert() -> str:
    return """
        INSERT INTO evidence_assessments (
            id, organization_id, workflow_id, requirement_id, evidence_id,
            evidence_file_id, evidence_checksum, revision, status,
            model_provider, model_name, initiated_by_user_id, initiated_at,
            lease_token, lease_expires_at
        ) VALUES (
            :id, :organization_id, :workflow_id, :requirement_id, :evidence_id,
            :evidence_file_id, :checksum, :revision, 'pending',
            'test', 'probe', :user_id, :now, :lease_token, :lease_expires_at
        )
    """


def _decision_insert() -> str:
    return """
        INSERT INTO evidence_review_decisions (
            id, organization_id, workflow_id, requirement_id, evidence_id,
            assessment_id, basis, action, outcome, explanation,
            reviewer_user_id, decided_at
        ) VALUES (
            :id, :organization_id, :workflow_id, :requirement_id, :evidence_id,
            :assessment_id, 'assessment', 'reject', 'rejected', 'reason',
            :user_id, :now
        )
    """


def _reject(connection, statement: str, params: dict) -> None:
    transaction = connection.begin()
    with pytest.raises(SQLAlchemyError):
        connection.execute(text(statement), params)
    transaction.rollback()
