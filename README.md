# CommitmentOps AI

Portfolio-oriented production foundation for **commitment and deadline accountability**.

The product answers:

> What did we promise? Who owns it? When is it due? What evidence do we have? Are we on track? What's missing? Who needs to act? What does management need to know?

The first use case is grant deliverable accountability. The domain stays general enough for compliance requirements, vendor contracts, customer implementations, regulatory reporting, and other commitment workflows.

CommitmentOps is organized as three agents. Implemented behavior, partial foundations, and planned work are separated below. The detailed source is [docs/THREE_AGENT_ARCHITECTURE.md](docs/THREE_AGENT_ARCHITECTURE.md).

| Agent | Name | Current state |
| --- | --- | --- |
| 1 | Document Intelligence | Implemented for PDF and DOCX: document intake, bounded extraction, structured interpretation, candidate discovery, completeness assessment, and human approval |
| 2 | Behavioral Intelligence | Partial foundation: deterministic overdue and blocked assistance proposals, human decisions, execution, and outcome measurement. Predictive behavioral AI is not implemented |
| 3 | Deliverable Verification | Evidence Intelligence: authorized staff and the agent can retrieve private evidence, the agent records a grounded recommendation, and staff make the final decision. A recommendation does not complete the deliverable. |

The HTTP foundation is in place: a **deterministic accountability domain**, durable SQL persistence for workflows, discovery, and assistance, verified JWT authentication, organization isolation with PostgreSQL row-level security, and a versioned API. A same-origin browser interface lists and creates workflows and can upload, read, and review source documents for the signed-in organization.

## Architecture

| Concern | Choice |
| --- | --- |
| Language | Python 3.11+ |
| API | FastAPI |
| Validation | Pydantic / pydantic-settings |
| Data | SQLAlchemy 2.x; PostgreSQL production target; SQLite tests |
| Auth | Supabase-compatible asymmetric JWT verification |
| Files | Private S3-compatible object storage for evidence and source documents |
| AI | OpenAI-compatible chat completions with a JSON response. Default model `gpt-4o-mini`. Claude is not integrated |
| Deploy | Railway, hosted desktop web application |
| Source | GitHub |

Design rules:

- Deterministic business rules stay in application code, not in the model.
- AI may interpret, extract, classify, summarize, and recommend. It must not silently invent an organizational requirement.
- AI-discovered requirements need provenance and human review before they become authoritative.
- Secrets live in environment configuration. They are never committed.

## Repository layout

```
app/                 FastAPI application
  api/               Health and versioned HTTP routes/schemas
  application/       Use cases orchestrating domain and persistence
    document_intake.py
    document_interpretation.py
    evidence_assessment.py
    evidence_review.py
    assistance.py
  config.py          Environment-backed settings
  domain/            Deterministic accountability model (no HTTP)
    discovery.py     Source, candidate, completeness, review, learning signals
    document_text.py Bounded PDF and DOCX text extraction
    assistance.py    Overdue and blocked proposal rules
  persistence/       SQLAlchemy records and transactional repositories
  web/               Same-origin browser interface
  main.py            Application factory
docs/THREE_AGENT_ARCHITECTURE.md
migrations/          Alembic schema migrations
tests/               Pytest suite
.env.example         Documented environment variable names (no secrets)
Dockerfile           Container image for Railway
```

## Domain

`app.domain` is independent of FastAPI. Authoritative state is created and transitioned in Python:

| Concept | Role |
| --- | --- |
| Workflow | Named effort (grant, compliance, vendor, implementation, reporting, or general) with a lifecycle |
| Requirement | Promised work: owner, optional supervisor/due date/target, evidence expectation, provenance |
| Person | Accountable human (owner, supervisor, reviewer, submitter) |
| Evidence | Submitted proof associated with a requirement |
| Provenance | How the requirement was introduced (`organization_template`, `document_explicit`, `ai_inferred`, `user_provided`, `system_derived`) |
| Review | Human approval gate; AI-inferred requirements cannot start as authoritative |

Progress aggregation, risk, permissions, and complete security auditing are
deferred.

## Accountability API

Slice 4 exposes `/api/v1` operations to create, list, and retrieve workflows;
add requirements; transition workflow and requirement lifecycles; and approve,
reject, or resubmit requirement reviews. HTTP handlers validate explicit
request schemas and delegate use cases to `WorkflowService`. The service loads
aggregates through `WorkflowRepository`, invokes existing domain methods, and
saves through the same transactional repository and audit boundary.

All `/api/v1` workflow operations require a verified bearer JWT and an
`X-Organization-ID` context header. The header only selects a tenant context;
it grants no access by itself. The authenticated JWT subject must have an
active persisted membership in that organization. Lists and direct or nested
workflow operations use the same organization-scoped repository boundary, and
an inaccessible workflow is reported as `404`.

Errors use a consistent envelope:

```json
{
  "error": {
    "code": "invalid_transition",
    "message": "cannot complete a workflow in status draft"
  }
}
```

Missing or invalid authentication returns `401`, inactive or missing
organization membership returns `403`, inaccessible resources return `404`,
invalid request/domain data returns `422`, invalid lifecycle or association
conflicts return `409`, and bounded authentication or persistence
unavailability returns `503` without exposing internal configuration.

AI-inferred requirements created through the API remain pending and
non-authoritative until the review endpoint receives an explicit approval.
Review endpoints do not accept an authoritative reviewer identity from the
request body. The reviewer ID and audit actor are the verified JWT subject.
The signed email claim is stored only as the reviewer display name; it is not
proof that the address is owned or verified. Owner and supervisor IDs are
generated by the server. A client-supplied person ID is rejected.

Organization membership is required on every protected route. On PostgreSQL,
application transactions also run as `commitmentops_app` under forced
row-level security. That role does not bypass row-level security, and request
handlers cannot turn enforcement off. There is still no administrative
membership API, role-based permissions, or token revocation cache. The audit
history is append-only persistence activity, not a tamper-proof security log.
Complete deployment hardening and authorization policy review are still
required before using sensitive organizational data.

## Persistence and audit foundation

The persistence layer stores the authoritative workflow aggregate:

- organizations, user memberships, and workflow organization ownership;
- workflows and lifecycle status;
- requirements, ownership, supervisors, dates, targets, provenance, review
  metadata, status, and evidence expectations;
- referenced people, including owners, supervisors, reviewers, and evidence
  submitters; and
- evidence descriptions, types, references, submission timestamps, submitters,
  and status.

Domain models remain independent of SQLAlchemy. `WorkflowRepository` translates
between the existing Pydantic domain and relational records. It supports saving
one complete workflow aggregate, organization-scoped retrieval and listing,
and filtering by workflow type or status. Missing identifiers return `None`.
The repository rejects cross-organization workflow reassignment and duplicate
or inconsistent requirement and evidence associations rather than silently
reassigning them.

A workflow and all related people, requirements, evidence, and its audit event
are committed in one transaction. A failed record or audit insert rolls back
the entire save. On PostgreSQL a person insert is accepted only when that same
transaction already references the person from a requirement or evidence row
the caller can write. People stay shared records and are not assigned to an
organization. An SQLite file created with the earlier form of revision
`20261009_01` keeps immediate person foreign keys and may need to be
recreated. Fresh SQLite databases and PostgreSQL databases upgraded to head
are unaffected. Persisted identifiers and review state are reconstructed
without promoting pending AI-inferred requirements.

PostgreSQL is the production target and is compatible with Supabase PostgreSQL.
The standard suite uses isolated SQLite files. Alembic uses an explicit URL
when the migration config already has one. Otherwise it uses
`MIGRATION_DATABASE_URL`, or `DATABASE_URL` when the migration URL is empty.
On PostgreSQL that opened login must be a superuser, or a non-superuser with both `CREATEROLE` and `BYPASSRLS`. The hosted Supabase `postgres` role meets that requirement. A login with only `CREATEROLE` is refused.
An underprivileged runtime login is refused before any schema change.
Application startup does not connect or apply migrations.

### PostgreSQL integration tests

Unit tests do not need PostgreSQL:

```bash
pytest
pytest -m "not postgres"
```

PostgreSQL integration tests are marked `postgres`. They read only
`TEST_DATABASE_URL`, from the process environment or from that exact key in
the untracked `.env` file. They never read `DATABASE_URL` and do not fall
back to it. When `TEST_DATABASE_URL` is absent, those tests skip. The SQLite
suite, SQLite migration behavior, and offline PostgreSQL SQL rendering still
run. A skipped integration run does not verify a live PostgreSQL migration,
`alembic check` against PostgreSQL, or Supabase.

```bash
pytest -m postgres
```

`TEST_DATABASE_URL` must be a PostgreSQL URL for a database where a new schema
can be created. A URL is not treated as safe because it contains the word
`test`. Before any schema change, the harness:

- rejects SQLite, template databases, and any schema other than a new
  `commitmentops_test_` plus 16 hex characters;
- rejects Supabase-managed names, including `public`, `auth`, `storage`,
  `extensions`, `graphql`, `realtime`, and `supabase_migrations`;
- creates one schema that does not already exist;
- pins Alembic's version table and application connections to that schema;
- drops only that schema afterward, and only after the catalog name and
  the session's current schema both match it, `public` is still present,
  and no other schema references it.

Application connections for that schema set `search_path` at startup and
again on connect. A checkout whose current schema does not match is refused
before use. Row cleanup is schema-qualified, so it does not follow a reset
`search_path` back to `public`. Supabase permission to create this schema has
not been verified. Leave `TEST_DATABASE_URL` unset until an isolated target
is confirmed; the integration tests then skip and do not connect.

If isolation cannot be established, the test fails closed. It does not migrate,
truncate, or drop `public`.

Keep connection strings out of Git. Put `DATABASE_URL` in the untracked `.env`
or in the host environment. Set `TEST_DATABASE_URL` separately, with no real
value in `.env.example`.

Do not publicly deploy this application with real or sensitive data until the
remaining security and operational gaps are addressed. Those include membership
administration, token revocation, and production provisioning. PostgreSQL
row-level security is enforced for every application transaction. Organization
and membership bootstrap stays on a superuser or `BYPASSRLS` connection.
Request handlers cannot turn enforcement off. Live Supabase role provisioning
has not been validated.

Set `DATABASE_URL` only through local or deployment environment configuration.
Conventional `postgresql://` provider URLs are normalized to the psycopg 3
driver. Apply migrations with:

```bash
alembic upgrade head
```

The Docker image includes `alembic.ini` and the complete `migrations/` tree.
Building, migrating, and starting are separate operations:

```bash
# Build the image.
docker build -t commitmentops .

# In a shell where DATABASE_URL has been exported, stop if it is unset.
: "${DATABASE_URL:?Export DATABASE_URL before running migrations}"

# Deliberately apply migrations.
docker run --rm -e DATABASE_URL commitmentops alembic upgrade head

# Before serving protected traffic, require all runtime configuration.
: "${AUTH_ISSUER:?Export AUTH_ISSUER before starting the API}"
: "${AUTH_AUDIENCE:?Export AUTH_AUDIENCE before starting the API}"
: "${AUTH_JWKS_URL:?Export AUTH_JWKS_URL before starting the API}"

# Start the application; startup does not run migrations.
docker run --rm -p 8000:8000 \
  -e PORT=8000 \
  -e DATABASE_URL \
  -e AUTH_ISSUER \
  -e AUTH_AUDIENCE \
  -e AUTH_JWKS_URL \
  commitmentops
```

Export `DATABASE_URL` before running the migration command. When that login
cannot create roles and bypass row-level security, also export
`MIGRATION_DATABASE_URL` for the privileged login and pass it to the migration
container. On hosted Supabase that privileged login is the project `postgres`
role, not the restricted runtime role and not the service-role key. The
command deliberately receives those existing environment values without
placing a connection string in source or shell history. The image's default
command starts only uvicorn; it does not apply migrations automatically.

Railway should supply `DATABASE_URL` through service variables. Supply
`MIGRATION_DATABASE_URL` as well when the runtime login must stay restricted.
No connection string or credential belongs in Git. Production schema changes
must use migrations rather than runtime table creation. The migration grants
the runtime login membership in `commitmentops_app` only. It does not grant
superuser, row-level-security bypass, schema ownership, or migration rights,
and it refuses an existing `commitmentops_app` role that is not already
`NOLOGIN`, `NOSUPERUSER`, `NOBYPASSRLS`, `NOCREATEDB`, and `NOCREATEROLE`.

The legacy placeholder is identified by the UUID
`00000000-0000-0000-0000-000000000001`, not by its name. The upgrade inserts
that UUID as "Legacy Unassigned" and assigns pre-existing workflows to it.
Later renames do not create a new organization, so the guard still treats
that row as the placeholder. Downgrade is refused while any other
organization UUID exists, including an organization with no memberships and
no workflows, while any membership exists on any organization, or while any
workflow is assigned outside the placeholder UUID. Those checks run before
any table or column is dropped, so a nonlegacy organization row cannot be
discarded by this downgrade. Export or deliberately remove those tenant
records first.

A renamed placeholder can still be downgraded when it is the only
organization, it has no memberships, and every workflow uses its UUID. That
downgrade drops the organizations table, including the edited name, and
removes `workflows.organization_id`. The workflow rows remain, without a
tenant assignment. The name is not recovered. Continuing below this revision
then drops the earlier accountability tables as well.

Every successful repository save appends a workflow audit event in the same
transaction. Events contain an event identifier and UTC timestamp, workflow
identifier, create/update operation, bounded before/after accountability
snapshots, and optional actor and correlation references. API-originated actor
references are the verified JWT subject UUID. The repository exposes audit
history as read-only and provides no update or delete operation.

This history records persistence activity; it is not tamper-proof security
logging or evidence of regulatory compliance.

## Agent 1 — Document Intelligence

CommitmentOps treats source documents as evidence about potential commitments,
not as organizational truth. An authorized member uploads a PDF or DOCX. The
application stores the file under a server-generated `sources/` key, extracts
bounded text, and asks the configured OpenAI-compatible model for structured
candidates. Discovery, review, and feedback follow this flow:

```text
Grant document
  -> candidate requirement discovery
  -> completeness assessment
  -> human review
  -> authoritative Requirement after approval
  -> validated feedback signal
```

A `RequirementCandidate` and a `Requirement` are deliberately different
objects. Every candidate remains non-authoritative, including
`document_explicit` candidates. Approval is the only candidate operation that
creates an existing Slice 1 `Requirement`, and it records the human approval on
that requirement. Rejection creates no requirement. AI-inferred candidates
therefore cannot bypass the existing human-approval protection.

Candidate completeness is deterministic. Title, description, owner, and
evidence expectation are required to cross the authority boundary. Due date,
target, and supervisor are tracked as optional accountability information.
Missing values are reported; they are never invented.

Source traceability retains the source document, any known page/section/heading
or other source reference, provenance, discovery reason, confidence, and
requirement-versus-deliverable classification. Unknown source details stay
unset.

Each human approval or rejection emits a `LearningSignal` alongside the review
decision. It contains immutable snapshots of:

- what discovery originally predicted;
- what the human actually reviewed, including corrections;
- the source and discovery metadata;
- the human decision and reviewer; and
- the resulting requirement characteristics, when approval created one.

A human-added requirement that discovery missed can also be recorded as a
learning signal. Learning signals are feedback about system performance; they
are not requirements and cannot approve requirements. The original discovery
remains separate from the reviewed or corrected candidate and the human
decision, so later evaluation can distinguish AI output from validated human
feedback.

The optional organization reference on source metadata keeps validated feedback
groupable for future organization-specific terminology, formats, evidence
patterns, and workflow conventions.

A review decision and its learning signal are stored as separate rows. The
decision records the authenticated reviewer and the server decision time with
the candidate. The learning signal keeps the original discovery, the reviewed
candidate, the resulting requirement characteristics, and the source document
and source location. Those rows are inserted once; a later save that would
change them is refused. Revising a rejected candidate returns it to pending
review and leaves the earlier signal in place. Source documents are uploaded
files plus traceable metadata. API responses omit the storage key and checksum.
Candidates stay non-authoritative. This path does not train a model or
implement embeddings, vector databases, retrieval-augmented generation (RAG),
fine-tuning, or autonomous retraining. Claude is not integrated. Future
learning must continue to use validated human outcomes rather than unreviewed
model output.

The PDF and DOCX reader is a bounded parser. It accepts the supported samples
used by the application and rejects oversized, malformed, and decompression-bomb
inputs. It is not a general PDF library, so some real FlateDecode files can
produce no usable text. A missing `LLM_API_KEY` or `LLM_API_BASE_URL` fails
that document with `interpretation_unavailable`.

## Agent 2 — Behavioral Intelligence

Factual workflow events are appended to the existing audit history when a
workflow save changes audited state. An unchanged save appends nothing.
Assistance proposals are detected from an overdue or blocked requirement, then
approved, rejected, or dismissed by an authenticated member. Execution records
that check and measures the requirement afterward. It does not change
reminders, assignments, or engagement strategy. This is the implemented
foundation. Predictive behavioral analysis, personalized assistance, and model
training are not implemented.

The planned behavioral-intelligence work will:

- observe relevant workflow events, deliverable progress, evidence collection,
  submissions, communications, responses, blockers, and deadlines;
- identify potential individual work patterns and organizational bottlenecks
  from recorded evidence;
- preserve observations, hypotheses, confidence, recommendations,
  interventions, approvals, and measured outcomes as distinct concepts;
- recommend personalized assistance based on observed evidence and prior
  outcomes; and
- keep behavioral feedback logically separate from document and requirement
  discovery feedback.

An engagement strategy must not change automatically. Any proposed change must
receive explicit human approval first. The future system must record the
proposed change, approver, decision, decision timestamp, executed change, and
subsequent outcome so recommendations can be evaluated without conflating a
proposal with an action or result.

Planned behavioral recommendations must avoid invasive surveillance,
unsupported conclusions about employee motivation, punitive profiling, and
treating individual behavior as the explanation for systemic process problems.
Recommendations must remain evidence-based, reviewable, and subordinate to
human judgment.

## Agent 3 — Evidence Intelligence

Evidence can be recorded against a requirement, including through a submission
link. Submitted files go to private S3-compatible object storage. The
application generates the key and does not return an object URL or use
`SUPABASE_SERVICE_ROLE_KEY` as the storage credential. Source-document keys
and evidence keys are different, so storage cleanup does not treat a source
document as evidence.

An authenticated member of the organization can download the file from the
requirement. The response is an attachment with `X-Content-Type-Options:
nosniff`. The browser never receives the storage key, a credential, or a
public object URL. Files remain `unscanned`. Download does not mean the file
is malware-free. Malware scanning is not implemented.

A member can start an evidence assessment. The agent reads the file through
that same authorized path, extracts text from PDF, DOCX, or CSV when the
existing reader can do so, and compares the text with the approved requirement
the evidence was submitted for. Each finding is `met`, `partially_met`,
`not_met`, `insufficient_information`, or `not_assessable`. An excerpt is kept
only when it appears in the extracted text. The application derives the
recommendation (`accept`, `partially_accept`, `reject`, or
`needs_human_review`) from those findings. Confidence is the assessor's stated
certainty that a finding matches the cited evidence. It is not proof and it is
not a staff decision.

Staff accept, reject with a reason, or override with an explanation only after
a completed assessment. A pending assessment holds a 120-second lease. An
expired or failed assessment can be retried, and the earlier attempt stays in
the history. If the assessment failed, staff can still download the evidence
and record a separate manual decision with an explanation. The reviewer is the
verified JWT subject. The original recommendation stays on the assessment.
Accepting evidence does not complete the requirement. Requirement completion
remains a separate staff action.

Images and spreadsheets are stored and downloadable, but the current extractor
cannot read them, so those assessments fail safely as `not_assessable`.
The standard tests use a scripted assessor. They do not call a live model.

```bash
pytest tests/domain/test_evidence_review.py tests/api/test_evidence_review_api.py tests/api/test_evidence_uploads.py
```

## Reporting and approval architecture (planned)

The following capabilities are confirmed requirements for future slices and do
not exist in the current implementation:

- weekly operational reports and monthly management reports;
- multiple authorized email recipients per workflow, including recipient
  management;
- multiple designated engagement approvers;
- configurable approval policies supporting either one authorized approver or
  all designated approvers; and
- enforcement that no proposed engagement change executes until its applicable
  approval condition is satisfied.

Future reports should cover deliverables, owners, deadlines, outstanding and
overdue work, evidence, submissions, communication history, responses, emerging
patterns, recommendations, and approval decisions. Communication reporting
should distinguish attempted, sent, delivered, and acknowledged states whenever
the underlying channel makes those states available.

Reports must be versioned and access-controlled, with generation timestamps,
source-data references, authorized recipients, and delivery outcomes. Scheduled
generation, email delivery, predictive behavioral analysis, recipient
management, and multiple-approver workflows are planned only. The current
domain does implement deterministic overdue and blocked assistance proposals.

## Local setup

Requires Python 3.11+.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Edit `.env` locally when integrations need credentials. Do not put real keys in source, tests, or docs.
Set `DATABASE_URL` before running Alembic or application persistence operations.

### Authentication and organization bootstrap

Protected requests are verified against an asymmetric JWKS endpoint. For a
Supabase project, configure:

```bash
AUTH_ISSUER=https://<project-ref>.supabase.co/auth/v1
AUTH_AUDIENCE=authenticated
AUTH_JWKS_URL=https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json
```

These values are public verification metadata, not signing secrets. When
`ENVIRONMENT=production`, `AUTH_JWKS_URL` must be an absolute `https://` URL
with a host. HTTP, missing schemes, and malformed URLs fail closed before any
key lookup. Development and test processes can use a local HTTP JWKS fixture
by constructing the verifier directly; there is no setting that turns the
production HTTPS requirement off.

The API accepts only `RS256` and `ES256` tokens and requires signed `sub`, `email`,
`iss`, `aud`, `iat`, and `exp` claims. The subject UUID is the authenticated
identity used for membership and audit attribution. The email claim must be
usable as a reviewer display name, but a signature over that string does not
establish email ownership. `email_verified` is not required. Legacy symmetric
JWT signing is intentionally not supported. Missing verification configuration,
an unreachable JWKS endpoint, or an unreadable JWKS document fails closed
without returning token or key material. Invalid tokens fail separately from
authentication-service outages.

After applying migrations, an operator must deliberately bootstrap at least one
organization and active membership. Use a newly generated organization UUID
and the authenticated user's Supabase `sub` UUID:

```sql
INSERT INTO organizations (id, name)
VALUES ('<organization-uuid>', '<organization-name>');

INSERT INTO organization_memberships (organization_id, user_id, is_active)
VALUES ('<organization-uuid>', '<supabase-user-sub-uuid>', TRUE);
```

Run this only through a controlled administrative database process. There is no
public membership-management endpoint in this slice. The migration preserves
pre-existing workflows under a fixed `Legacy Unassigned` organization with no
memberships; an operator must deliberately reassign and authorize that data
before it becomes API-accessible.

Clients send the verified access token and selected organization on each
protected workflow request:

```text
Authorization: Bearer <access-token>
X-Organization-ID: <organization-uuid>
```

The browser does not choose branding from a URL parameter. After sign-in it
calls `GET /api/v1/organizations`, which returns only organizations where the
token subject has an active membership, including resolved branding. Workflow
requests still send `X-Organization-ID` for the organization the user selected
from that list. The server continues to reject the request when that membership
is missing or inactive.

Optional branding columns may be set by the same administrative database
process. There is no theme editor. Blank or invalid values fall back to the
organization name, no logo, `#1B3A4B`, `#B08D57`, and no custom favicon.
Logo and favicon values must be credential-free `https://` URLs. Colors must
be `#RGB` or `#RRGGBB`.

```sql
UPDATE organizations
SET display_name = '<display-name>',
    logo_url = 'https://cdn.example/logo.png',
    primary_color = '#1B3A4B',
    accent_color = '#B08D57',
    favicon_url = 'https://cdn.example/favicon.png'
WHERE id = '<organization-uuid>';
```

Apply the branding migration with Alembic before expecting those columns.
Startup does not run migrations.

### Browser interface

The interface is served by the same FastAPI process at `/`. It is a set of
reusable views—sign-in, organization shell, workflow list, create form, and
workflow detail—rather than a layout bound to one hostname. Workflow detail
can upload a PDF or DOCX, ask the server to read it, and approve or reject
the resulting candidates. Embedding, iframes, custom domains, and cross-site
authentication are not supported.

Sign-in uses the Supabase Auth password grant with the publishable anon key
from `GET /api/v1/client-config`. The service-role key is never sent to the
browser. The sign-in screen uses default CommitmentOps branding because the
organization is not known until the session exists. After authentication, the
shell uses the active organization's branding.

Set these Railway or local variables in addition to `DATABASE_URL` and the
`AUTH_*` values:

```bash
SUPABASE_URL=https://<project-ref>.supabase.co
SUPABASE_ANON_KEY=<publishable-anon-key>
```

`SUPABASE_SERVICE_ROLE_KEY` remains server-only and is not required for this
interface. Leave it unset in the browser and out of Git.

## Development commands

Run the API:

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

- Browser: `http://127.0.0.1:8000/`
- Health: `GET http://127.0.0.1:8000/health`
- Accountability API: `http://127.0.0.1:8000/api/v1/workflows`
- OpenAPI docs: `http://127.0.0.1:8000/docs` (disabled when `ENVIRONMENT=production`)

Run tests:

```bash
pytest
pytest -m "not postgres"
```

`pytest` runs the SQLite unit tests. PostgreSQL integration tests run only
when `TEST_DATABASE_URL` is set; otherwise they skip. A skip does not verify
PostgreSQL or Supabase. See Persistence and audit foundation for the
isolation rules.

`tests/persistence/test_clean_postgres_migration.py` migrates a new database
from an empty `public` schema to the repository head, then runs that upgrade
again. It runs only when `TEST_DATABASE_URL` is a loopback PostgreSQL URL and
refuses any other host. It does not read `DATABASE_URL` or contact a hosted
Supabase project.

## Configuration

Application startup itself does not connect to the database or JWKS endpoint.
`DATABASE_URL` is the application runtime connection. Its login must be able
to assume `commitmentops_app` and must not itself be privileged. Alembic uses
`MIGRATION_DATABASE_URL` when it is set. When it is empty, Alembic opens
`DATABASE_URL` and, on PostgreSQL, continues only if that login is a superuser
or has both `CREATEROLE` and `BYPASSRLS`. `TEST_DATABASE_URL` is read only by
PostgreSQL integration tests. It is never a fallback for the application or
for Alembic, and it must point at a disposable database rather than the
Supabase project used by `DATABASE_URL`. Leaving it unset skips those tests;
the skip is not a successful migration. Application transactions on PostgreSQL run as
`commitmentops_app` with transaction-local user and organization settings.
Before that switch, the connected runtime login is refused when it is a
superuser, has `BYPASSRLS`, or can assume a superuser, RLS-bypass,
`CREATEROLE`, `CREATEDB`, or schema/table-owner role, including through
indirect membership and including when that login is also the migration login.
Missing context returns no rows. A separate restricted runtime login can be
granted membership in `commitmentops_app` only. A Supabase Session Pooler
username `<role>.<project-ref>` is accepted only when `<project-ref>` is the
project host in `SUPABASE_URL`. The extracted role is the name that is
validated and granted. Authentication configuration is required when serving
protected API requests.

| Variable | Purpose |
| --- | --- |
| `ENVIRONMENT` | `development`, `test`, or `production` |
| `LOG_LEVEL` | Process log level |
| `PORT` | HTTP port (Railway sets this; local default is 8000) |
| `DATABASE_URL` | Runtime PostgreSQL URL. The login is refused when it is privileged, even if it is also the migration login |
| `MIGRATION_DATABASE_URL` | Alembic URL. The login must be a superuser or have both `CREATEROLE` and `BYPASSRLS` (the Supabase `postgres` role). Empty reuses `DATABASE_URL`, which PostgreSQL rejects when that login cannot administer roles and bypass row-level security |
| `TEST_DATABASE_URL` | Disposable PostgreSQL URL used only by integration tests. Unset skips those tests and does not verify the database |
| `AUTH_ISSUER` | Exact trusted JWT issuer |
| `AUTH_AUDIENCE` | Required JWT audience, normally `authenticated` for Supabase |
| `AUTH_JWKS_URL` | Trusted public JWKS endpoint for signing-key lookup |
| `SUPABASE_URL` | Supabase project URL returned to the browser for Auth |
| `SUPABASE_ANON_KEY` | Publishable Supabase key returned to the browser |
| `SUPABASE_SERVICE_ROLE_KEY` | Server-only Supabase key; never expose to clients or the interface |
| `LLM_API_KEY` | Provider credential for document interpretation and evidence assessment. Empty disables the model. Document processing fails with `interpretation_unavailable`. Evidence assessment fails with `assessment_unavailable` |
| `LLM_API_BASE_URL` | OpenAI-compatible API origin. Required together with `LLM_API_KEY`. Evidence assessment sends extracted evidence only to an `https` origin, or to `http` on localhost |
| `LLM_MODEL` | Chat model name. Defaults to `gpt-4o-mini`. This is not a Claude integration |

## Deployment

Railway can build from the `Dockerfile`. The image includes `app/web` and
serves it from the same origin as the API. The container starts uvicorn on
`$PORT` and expects `/health` as the liveness path. Supply `DATABASE_URL`,
`MIGRATION_DATABASE_URL` for the privileged migration login, the three `AUTH_*`
values, `SUPABASE_URL`, and `SUPABASE_ANON_KEY` through Railway service
variables, not Git. Do not put `SUPABASE_SERVICE_ROLE_KEY` in frontend
configuration.

Before serving the new interface, from a machine that can reach the production
database, set `MIGRATION_DATABASE_URL` to a superuser or to the Supabase
`postgres` role (`CREATEROLE` and `BYPASSRLS`) and `DATABASE_URL` to a separate
restricted runtime login. Do not point `TEST_DATABASE_URL` at that project.
Alembic opens the migration URL:

```bash
alembic upgrade head
```

After that upgrade commits, run the read-only runtime preflight. It opens
`DATABASE_URL`, compares `session_user` with the parsed runtime role, reuses
the request-time privilege refusal, and checks membership in
`commitmentops_app`. It grants nothing and changes no schema:

```bash
python -c "from app.persistence.rls import verify_configured_runtime_session; verify_configured_runtime_session()"
```

Then bootstrap an organization and active membership if that has not already
been done, and optionally set branding with the SQL above. Application startup
does not apply migrations. Existing organization and membership rows are kept;
the branding columns are added as null.

Manual deployment after review:

1. Commit and push the reviewed changes.
2. Confirm Railway has separate database credentials. `DATABASE_URL` is the
   restricted runtime login. `MIGRATION_DATABASE_URL` is a different login
   that is a superuser or has `CREATEROLE`. Also confirm `AUTH_ISSUER`,
   `AUTH_AUDIENCE`, `AUTH_JWKS_URL`, `SUPABASE_URL`, and `SUPABASE_ANON_KEY`.
3. Deploy the service from the Dockerfile.
4. Run `alembic upgrade head` with both database variables set. Alembic uses
   the migration login for schema changes. Do not rely on process startup to
   do this.
5. Run the read-only runtime preflight with `DATABASE_URL`. `session_user`
   must be the parsed runtime role, that role must pass the existing privilege
   checks, and it must be a member of `commitmentops_app`.
6. Open the Railway domain, sign in with a Supabase user that has an active
   membership, and confirm the workflow list.

## What this foundation does not include

Do not publicly deploy this application with real or sensitive data until the
remaining security and operational gaps are addressed.

Role-based or administrative authorization, membership-management endpoints,
a theme editor, embedding or custom domains, live Supabase role provisioning,
production Supabase provisioning, CSV ingestion, a general PDF library,
embeddings, recognition engines, RAG, model training or retraining, predictive
behavioral analysis, malware scanning, autonomous evidence acceptance, scheduled reports, email
delivery, and multiple-approver workflows. Document Intelligence, Behavioral
Intelligence, and Deliverable Verification keep separate records. See
[docs/THREE_AGENT_ARCHITECTURE.md](docs/THREE_AGENT_ARCHITECTURE.md).
