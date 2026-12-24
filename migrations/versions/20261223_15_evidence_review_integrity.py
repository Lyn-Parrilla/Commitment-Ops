"""Tie evidence-review rows to the workflow, requirement, evidence, and file.

Revision ID: 20261223_15
Revises: 20261223_14
Create Date: 2026-12-23

The application checks these relationships before it writes. The database
did not. A mismatched workflow, requirement, evidence file, or decision
could be stored if a writer bypassed the service. Composite foreign keys
close that gap. The assessment immutability trigger function is also
removed from PUBLIC execute.

Downgrade drops only the constraints and grants added here. It does not
delete assessment or decision rows.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from uuid import UUID

from alembic import op
import sqlalchemy as sa

revision: str = "20261223_15"
down_revision: str | None = "20261223_14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_PREDECESSOR = "20261223_14"
_LEGACY_ORGANIZATION_ID = UUID("00000000-0000-0000-0000-000000000001")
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
    with op.batch_alter_table("evidence") as batch:
        batch.create_unique_constraint(
            "uq_evidence_id_requirement_id",
            ["id", "requirement_id"],
        )
    with op.batch_alter_table("evidence_files") as batch:
        batch.create_unique_constraint(
            "uq_evidence_files_id_evidence_id",
            ["id", "evidence_id"],
        )
    with op.batch_alter_table("evidence_assessments") as batch:
        batch.create_unique_constraint(
            "uq_evidence_assessments_relationship",
            ["id", "evidence_id", "requirement_id", "workflow_id", "organization_id"],
        )
        batch.create_foreign_key(
            "fk_evidence_assessments_requirement_workflow",
            "requirements",
            ["requirement_id", "workflow_id"],
            ["id", "workflow_id"],
            ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_evidence_assessments_workflow_organization",
            "workflows",
            ["workflow_id", "organization_id"],
            ["id", "organization_id"],
            ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_evidence_assessments_evidence_requirement",
            "evidence",
            ["evidence_id", "requirement_id"],
            ["id", "requirement_id"],
            ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_evidence_assessments_file_evidence",
            "evidence_files",
            ["evidence_file_id", "evidence_id"],
            ["id", "evidence_id"],
            ondelete="RESTRICT",
        )
    with op.batch_alter_table("evidence_review_decisions") as batch:
        batch.create_foreign_key(
            "fk_evidence_review_decisions_assessment_relationship",
            "evidence_assessments",
            [
                "assessment_id",
                "evidence_id",
                "requirement_id",
                "workflow_id",
                "organization_id",
            ],
            [
                "id",
                "evidence_id",
                "requirement_id",
                "workflow_id",
                "organization_id",
            ],
            ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_evidence_review_decisions_evidence_requirement",
            "evidence",
            ["evidence_id", "requirement_id"],
            ["id", "requirement_id"],
            ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_evidence_review_decisions_requirement_workflow",
            "requirements",
            ["requirement_id", "workflow_id"],
            ["id", "workflow_id"],
            ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_evidence_review_decisions_workflow_organization",
            "workflows",
            ["workflow_id", "organization_id"],
            ["id", "organization_id"],
            ondelete="RESTRICT",
        )
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    schema = _current_schema(bind)
    quoted = _quote(schema)
    bind.execute(
        sa.text(
            f"REVOKE ALL ON FUNCTION {quoted}.evidence_assessments_immutable() FROM PUBLIC"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not op.get_context().as_sql:
        _refuse_if_later_downgrade_would_fail(bind)
    if bind.dialect.name == "postgresql":
        schema = _current_schema(bind)
        quoted = _quote(schema)
        bind.execute(
            sa.text(
                f"GRANT EXECUTE ON FUNCTION {quoted}.evidence_assessments_immutable() TO PUBLIC"
            )
        )
    with op.batch_alter_table("evidence_review_decisions") as batch:
        batch.drop_constraint(
            "fk_evidence_review_decisions_workflow_organization",
            type_="foreignkey",
        )
        batch.drop_constraint(
            "fk_evidence_review_decisions_requirement_workflow",
            type_="foreignkey",
        )
        batch.drop_constraint(
            "fk_evidence_review_decisions_evidence_requirement",
            type_="foreignkey",
        )
        batch.drop_constraint(
            "fk_evidence_review_decisions_assessment_relationship",
            type_="foreignkey",
        )
    with op.batch_alter_table("evidence_assessments") as batch:
        batch.drop_constraint(
            "fk_evidence_assessments_file_evidence",
            type_="foreignkey",
        )
        batch.drop_constraint(
            "fk_evidence_assessments_evidence_requirement",
            type_="foreignkey",
        )
        batch.drop_constraint(
            "fk_evidence_assessments_workflow_organization",
            type_="foreignkey",
        )
        batch.drop_constraint(
            "fk_evidence_assessments_requirement_workflow",
            type_="foreignkey",
        )
        batch.drop_constraint(
            "uq_evidence_assessments_relationship",
            type_="unique",
        )
    with op.batch_alter_table("evidence_files") as batch:
        batch.drop_constraint("uq_evidence_files_id_evidence_id", type_="unique")
    with op.batch_alter_table("evidence") as batch:
        batch.drop_constraint("uq_evidence_id_requirement_id", type_="unique")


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


def _refuse_if_later_downgrade_would_fail(bind: sa.Connection) -> None:
    if _downgrade_includes(_PREDECESSOR):
        assessments = bind.execute(
            sa.text("SELECT COUNT(*) FROM evidence_assessments")
        ).scalar()
        decisions = bind.execute(
            sa.text("SELECT COUNT(*) FROM evidence_review_decisions")
        ).scalar()
        if assessments or decisions:
            raise RuntimeError(
                "refusing to downgrade while evidence assessments or review decisions exist."
            )
    if not _downgrade_includes("20261027_09"):
        return
    files = bind.execute(sa.text("SELECT COUNT(*) FROM evidence_files")).scalar()
    if files:
        raise RuntimeError(
            "refusing to downgrade while evidence files exist. "
            "Remove those private files through the application first."
        )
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
    membership_count = bind.scalar(sa.select(sa.func.count()).select_from(memberships))
    if (
        nonlegacy_organizations
        or assigned_workflows
        or membership_count
    ):
        raise RuntimeError(
            "Refusing to downgrade while non-legacy organizations, "
            "organization memberships, or non-legacy workflow assignments "
            "exist. Export or deliberately remove those tenant records "
            "before downgrading."
        )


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
