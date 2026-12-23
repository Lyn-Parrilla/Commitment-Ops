"""Store evidence assessments and staff decisions without rewriting history.

Revision ID: 20261223_14
Revises: 20261106_13
Create Date: 2026-12-23

Assessment rows and decision rows are append-only from the application's
point of view. A later assessment is a new revision. The application role
cannot read evidence storage keys directly. A security-definer locator
returns a key only for an active member of the current organization, and
only after the workflow, requirement, and evidence identifiers agree.

SQLite creates the tables and skips roles, grants, and the locator.
Downgrade refuses while assessment or decision rows exist.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from uuid import UUID

from alembic import op
import sqlalchemy as sa

revision: str = "20261223_14"
down_revision: str | None = "20261106_13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ASSESSMENTS = "evidence_assessments"
_DECISIONS = "evidence_review_decisions"
_APP_ROLE = "commitmentops_app"
_API_ROLES = ("anon", "authenticated", "service_role")
_POPULATED = (
    "refusing to downgrade while evidence assessments or review decisions exist."
)
_PREDECESSOR = "20261027_09"
_FILES = "evidence_files"
_LEGACY_ORGANIZATION_ID = UUID("00000000-0000-0000-0000-000000000001")
_EVIDENCE_POPULATED = (
    "refusing to downgrade while evidence files exist. "
    "Remove those private files through the application first."
)
_TENANT_POPULATED = (
    "Refusing to downgrade while non-legacy organizations, "
    "organization memberships, or non-legacy workflow assignments "
    "exist. Export or deliberately remove those tenant records "
    "before downgrading."
)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_DENIED_SCHEMAS = frozenset(
    {
        "auth",
        "storage",
        "extensions",
        "graphql",
        "graphql_public",
        "realtime",
        "supabase_migrations",
        "information_schema",
        "pg_catalog",
        "pg_toast",
        "vault",
        "commitmentops_crypto",
    }
)


def upgrade() -> None:
    op.create_table(
        _ASSESSMENTS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("requirement_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_file_id", sa.Uuid(), nullable=True),
        sa.Column("evidence_checksum", sa.String(length=64), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("recommendation", sa.String(length=30), nullable=True),
        sa.Column("findings", sa.JSON(), nullable=True),
        sa.Column("narrative", sa.JSON(), nullable=True),
        sa.Column("model_provider", sa.String(length=40), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("failure_code", sa.String(length=40), nullable=True),
        sa.Column("extraction_note", sa.Text(), nullable=True),
        sa.Column("initiated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("initiated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'failed')",
            name="ck_evidence_assessments_status",
        ),
        sa.CheckConstraint(
            "(status = 'pending' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (status <> 'pending')",
            name="ck_evidence_assessments_pending_lease",
        ),
        sa.CheckConstraint(
            "recommendation IS NULL OR recommendation IN ("
            "'accept', 'partially_accept', 'reject', 'needs_human_review')",
            name="ck_evidence_assessments_recommendation",
        ),
        sa.CheckConstraint("revision >= 1", name="ck_evidence_assessments_revision"),
        sa.CheckConstraint(
            "length(evidence_checksum) = 64",
            name="ck_evidence_assessments_checksum",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_evidence_assessments_organization_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["requirement_id"],
            ["requirements.id"],
            name="fk_evidence_assessments_requirement_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_id"],
            ["evidence.id"],
            name="fk_evidence_assessments_evidence_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "evidence_id",
            "revision",
            name="uq_evidence_assessments_evidence_revision",
        ),
    )
    op.create_index(
        "ix_evidence_assessments_organization",
        _ASSESSMENTS,
        ["organization_id"],
    )
    op.create_index("ix_evidence_assessments_evidence", _ASSESSMENTS, ["evidence_id"])
    op.create_index(
        "uq_evidence_assessments_one_pending",
        _ASSESSMENTS,
        ["evidence_id"],
        unique=True,
        sqlite_where=sa.text("status = 'pending'"),
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_table(
        _DECISIONS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("requirement_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_id", sa.Uuid(), nullable=False),
        sa.Column("assessment_id", sa.Uuid(), nullable=True),
        sa.Column("basis", sa.String(length=20), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("outcome", sa.String(length=30), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("original_recommendation", sa.String(length=30), nullable=True),
        sa.Column("reviewer_user_id", sa.Uuid(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('accept', 'reject', 'override', 'manual')",
            name="ck_evidence_review_decisions_action",
        ),
        sa.CheckConstraint(
            "basis IN ('assessment', 'manual')",
            name="ck_evidence_review_decisions_basis",
        ),
        sa.CheckConstraint(
            "outcome IN ('accepted', 'rejected', 'partially_accepted')",
            name="ck_evidence_review_decisions_outcome",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_evidence_review_decisions_organization_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_id"],
            ["evidence.id"],
            name="fk_evidence_review_decisions_evidence_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["assessment_id"],
            ["evidence_assessments.id"],
            name="fk_evidence_review_decisions_assessment_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "assessment_id",
            name="uq_evidence_review_decisions_assessment",
        ),
    )
    op.create_index(
        "ix_evidence_review_decisions_organization",
        _DECISIONS,
        ["organization_id"],
    )
    op.create_index(
        "ix_evidence_review_decisions_evidence",
        _DECISIONS,
        ["evidence_id"],
    )
    op.create_index(
        "uq_evidence_review_decisions_manual_evidence",
        _DECISIONS,
        ["evidence_id"],
        unique=True,
        sqlite_where=sa.text("assessment_id IS NULL"),
        postgresql_where=sa.text("assessment_id IS NULL"),
    )
    bind = op.get_bind()
    _install_immutability_trigger(bind)
    if bind.dialect.name != "postgresql":
        return
    schema = _current_schema(bind)
    _install_postgres(bind, schema)


def downgrade() -> None:
    bind = op.get_bind()
    if not op.get_context().as_sql and _downgrade_includes(_PREDECESSOR):
        _refuse_blocked_downgrade(bind)
    if not op.get_context().as_sql:
        assessments = bind.execute(sa.text(f"SELECT COUNT(*) FROM {_ASSESSMENTS}")).scalar()
        decisions = bind.execute(sa.text(f"SELECT COUNT(*) FROM {_DECISIONS}")).scalar()
        if assessments or decisions:
            raise RuntimeError(_POPULATED)
    if bind.dialect.name == "sqlite":
        bind.execute(sa.text("DROP TRIGGER IF EXISTS evidence_assessments_immutable"))
    if bind.dialect.name == "postgresql":
        schema = _current_schema(bind)
        quoted = _quote(schema)
        bind.execute(
            sa.text(
                f"DROP TRIGGER IF EXISTS evidence_assessments_immutable ON {quoted}.{_quote(_ASSESSMENTS)}"
            )
        )
        bind.execute(
            sa.text(f"DROP FUNCTION IF EXISTS {quoted}.evidence_assessments_immutable()")
        )
        bind.execute(
            sa.text(
                f"DROP FUNCTION IF EXISTS {quoted}.locate_member_evidence_file(uuid, uuid, uuid)"
            )
        )
        for table in (_DECISIONS, _ASSESSMENTS):
            qualified = f"{quoted}.{_quote(table)}"
            bind.execute(sa.text(f"ALTER TABLE {qualified} NO FORCE ROW LEVEL SECURITY"))
            bind.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant ON {qualified}"))
    op.drop_index("uq_evidence_review_decisions_manual_evidence", table_name=_DECISIONS)
    op.drop_index("ix_evidence_review_decisions_evidence", table_name=_DECISIONS)
    op.drop_index("ix_evidence_review_decisions_organization", table_name=_DECISIONS)
    op.drop_table(_DECISIONS)
    op.drop_index("uq_evidence_assessments_one_pending", table_name=_ASSESSMENTS)
    op.drop_index("ix_evidence_assessments_evidence", table_name=_ASSESSMENTS)
    op.drop_index("ix_evidence_assessments_organization", table_name=_ASSESSMENTS)
    op.drop_table(_ASSESSMENTS)


def _install_immutability_trigger(bind: sa.Connection) -> None:
    if bind.dialect.name == "sqlite":
        bind.execute(
            sa.text(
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
        )
        return
    if bind.dialect.name != "postgresql":
        return
    schema = _current_schema(bind)
    quoted = _quote(schema)
    bind.execute(
        sa.text(
            f"""
            CREATE FUNCTION {quoted}.evidence_assessments_immutable()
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
            """
        )
    )
    bind.execute(
        sa.text(
            f"""
            CREATE TRIGGER evidence_assessments_immutable
            BEFORE UPDATE ON {quoted}.{_quote(_ASSESSMENTS)}
            FOR EACH ROW
            EXECUTE PROCEDURE {quoted}.evidence_assessments_immutable()
            """
        )
    )


def _install_postgres(bind: sa.Connection, schema: str) -> None:
    quoted = _quote(schema)
    app = _quote(_APP_ROLE)
    for table in (_ASSESSMENTS, _DECISIONS):
        qualified = f"{quoted}.{_quote(table)}"
        bind.execute(sa.text(f"REVOKE ALL ON TABLE {qualified} FROM PUBLIC"))
        for role in _API_ROLES:
            bind.execute(
                sa.text(
                    f"""
                    DO $revoke$
                    BEGIN
                        IF EXISTS (
                            SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = '{role}'
                        ) THEN
                            EXECUTE 'REVOKE ALL ON TABLE {qualified} FROM {_quote(role)}';
                        END IF;
                    END
                    $revoke$;
                    """
                )
            )
        grants = (
            "SELECT, INSERT, UPDATE"
            if table == _ASSESSMENTS
            else "SELECT, INSERT"
        )
        bind.execute(sa.text(f"GRANT {grants} ON TABLE {qualified} TO {app}"))
        bind.execute(
            sa.text(
                f"""
                CREATE POLICY {table}_tenant ON {qualified}
                FOR ALL
                USING (
                    organization_id = {quoted}.app_current_organization_id()
                    AND {quoted}.app_is_active_member(organization_id)
                )
                WITH CHECK (
                    organization_id = {quoted}.app_current_organization_id()
                    AND {quoted}.app_is_active_member(organization_id)
                )
                """
            )
        )
        bind.execute(sa.text(f"ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY"))
        bind.execute(sa.text(f"ALTER TABLE {qualified} FORCE ROW LEVEL SECURITY"))
    bind.execute(
        sa.text(
            f"""
            CREATE FUNCTION {quoted}.locate_member_evidence_file(
                p_workflow_id uuid,
                p_requirement_id uuid,
                p_evidence_id uuid
            )
            RETURNS TABLE (
                file_id uuid,
                storage_key text,
                original_filename text,
                media_type text,
                checksum_sha256 text,
                scan_status text
            )
            LANGUAGE plpgsql
            STABLE
            SECURITY DEFINER
            SET search_path = pg_catalog
            AS $body$
            DECLARE
                tenant uuid;
            BEGIN
                tenant := {quoted}.app_current_organization_id();
                IF tenant IS NULL
                   OR NOT {quoted}.app_is_active_member(tenant) THEN
                    RETURN;
                END IF;
                RETURN QUERY
                SELECT files.id,
                       files.storage_key::text,
                       files.original_filename::text,
                       files.media_type::text,
                       files.checksum_sha256::text,
                       files.scan_status::text
                  FROM {quoted}.evidence_files AS files
                  JOIN {quoted}.evidence AS evidence
                    ON evidence.id = files.evidence_id
                  JOIN {quoted}.requirements AS requirements
                    ON requirements.id = evidence.requirement_id
                  JOIN {quoted}.workflows AS workflows
                    ON workflows.id = requirements.workflow_id
                 WHERE files.evidence_id = p_evidence_id
                   AND files.organization_id = tenant
                   AND evidence.requirement_id = p_requirement_id
                   AND requirements.workflow_id = p_workflow_id
                   AND workflows.organization_id = tenant;
            END
            $body$;
            """
        )
    )
    bind.execute(
        sa.text(
            f"REVOKE ALL ON FUNCTION {quoted}.locate_member_evidence_file(uuid, uuid, uuid) FROM PUBLIC"
        )
    )
    bind.execute(
        sa.text(
            f"GRANT EXECUTE ON FUNCTION {quoted}.locate_member_evidence_file(uuid, uuid, uuid) TO {app}"
        )
    )


def _downgrade_includes(target: str) -> bool:
    context = op.get_context()
    environment = context.environment_context
    if environment is None or environment.script is None:
        return False
    destination = environment.context_opts.get("destination_rev")
    if not isinstance(destination, str):
        return False
    heads = context.get_current_heads()
    if not heads:
        return False
    steps = environment.script._downgrade_revs(destination, heads)
    return any(
        getattr(getattr(step, "revision", None), "revision", None) == target
        for step in steps
    )


def _refuse_blocked_downgrade(bind: sa.Connection) -> None:
    populated = bind.execute(sa.text(f"SELECT COUNT(*) FROM {_FILES}")).scalar()
    if populated:
        raise RuntimeError(_EVIDENCE_POPULATED)
    organizations = sa.table("organizations", sa.column("id", sa.Uuid()))
    workflows = sa.table("workflows", sa.column("organization_id", sa.Uuid()))
    memberships = sa.table(
        "organization_memberships",
        sa.column("organization_id", sa.Uuid()),
    )
    nonlegacy_organizations = bind.scalar(
        sa.select(sa.func.count())
        .select_from(organizations)
        .where(organizations.c.id != _LEGACY_ORGANIZATION_ID)
    )
    assigned_workflows = bind.scalar(
        sa.select(sa.func.count())
        .select_from(workflows)
        .where(workflows.c.organization_id != _LEGACY_ORGANIZATION_ID)
    )
    membership_count = bind.scalar(
        sa.select(sa.func.count()).select_from(memberships)
    )
    if (
        nonlegacy_organizations is None
        or assigned_workflows is None
        or membership_count is None
        or nonlegacy_organizations
        or assigned_workflows
        or membership_count
    ):
        raise RuntimeError(_TENANT_POPULATED)


def _current_schema(bind: sa.Connection) -> str:
    if op.get_context().as_sql:
        return "public"
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar()
    if (
        not isinstance(schema, str)
        or _IDENTIFIER.fullmatch(schema) is None
        or schema in _DENIED_SCHEMAS
    ):
        raise RuntimeError("database schema is not valid")
    return schema


def _quote(identifier: str) -> str:
    if _IDENTIFIER.fullmatch(identifier) is None:
        raise RuntimeError("database identifier is not valid")
    return '"' + identifier + '"'
