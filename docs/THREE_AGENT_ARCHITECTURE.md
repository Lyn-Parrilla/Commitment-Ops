# CommitmentOps AI three-agent architecture

This is the detailed product architecture for CommitmentOps AI. The README summarizes it. When the two disagree, this document and the current source code decide what is implemented.

The product answers one accountability question through three agents:

> What did we promise? Who owns it? When is it due? What evidence do we have? Are we on track? What's missing? Who needs to act? What does management need to know?

The first use case is grant deliverable accountability. Workflow types also cover compliance, vendor contracts, customer implementations, regulatory reporting, and general commitments.

## How to read status

| Status | Meaning |
| --- | --- |
| Implemented | Present in the current application and covered by the existing domain, API, and tests |
| Partial foundation | A real, bounded capability exists. The broader product behavior is still planned |
| Planned | Not in the application. Documentation must not describe it as available |

## The three agents

| Agent | Name | Job | Status |
| --- | --- | --- | --- |
| 1 | Document Intelligence | Read a grant or contract and propose requirements for a person to approve | Implemented for the supported PDF and DOCX path |
| 2 | Behavioral Intelligence | Notice work that is overdue or blocked and record a human decision, execution, and outcome | Partial foundation |
| 3 | Evidence Intelligence | Retrieve submitted evidence, compare it with the approved requirement, recommend, and wait for a staff decision | Implemented for the bounded extraction path |

The agents share one workflow, one organization boundary, and one human-approval rule. An agent may recommend. It does not make an authoritative requirement or an engagement change by itself.

## Agent 1 — Document Intelligence

An authorized organization member uploads a grant agreement, contract, or related PDF or DOCX. The application stores the file, extracts bounded text, asks a configured language model for structured candidates, assesses completeness, and waits for a person to approve, reject, or correct each candidate.

### Implemented

- **Document intake.** `POST /api/v1/workflows/{workflow_id}/source-documents` accepts PDF and DOCX only. The server builds the storage key `sources/{organization}/{workflow}/{document}`. A caller-supplied storage key is rejected. The upload response does not include the storage key, checksum, or document text.
- **Extraction.** `extract_document_text` reads supported PDF and DOCX bytes. It keeps page text when the format provides it and does not invent missing text. Output is bounded by file size, PDF object count, decompressed stream size, compression ratio, DOCX entry limits, page count, and page length.
- **Structured interpretation.** When `LLM_API_KEY` and `LLM_API_BASE_URL` are set, interpretation uses an OpenAI-compatible `POST /chat/completions` call with a JSON response. The model defaults to `gpt-4o-mini` and can be changed with `LLM_MODEL`. Temperature is 0. The model may label a candidate `document_explicit` or `ai_inferred`. Invalid model output creates no candidates and fails the document. A missing key or base URL fails the document with `interpretation_unavailable`. Transient timeout, 429, and 5xx responses are retried once.
- **Candidate discovery.** Each interpreted obligation becomes a non-authoritative `RequirementCandidate` with provenance, classification, source location, discovery reason, and optional confidence. Candidates are persisted with the source document.
- **Completeness assessment.** Title, description, owner, and evidence expectation are required before approval can create a requirement. Due date, target, and supervisor are optional. Missing values are reported and are not invented.
- **Human approval.** The reviewer is the verified JWT subject, not a body field. Approval is the only candidate operation that adds a workflow requirement. Rejection creates no requirement. A person can revise a candidate and can record a requirement the reading missed. Each review stores a separate learning signal with immutable snapshots of the original discovery, the reviewed candidate, the source, the decision, and any resulting requirement.

### Partial

The PDF reader is a bounded parser in this repository, not a general PDF library. A stream with a plain zlib header is inflated under the output cap. Literal PDF text is kept. Many production PDFs use raw FlateDecode and can yield little or no text. DOCX reading is limited to `word/document.xml`. Long documents are truncated before they are sent to the model, and the truncation is recorded. There is no CSV ingestion.

### Planned, and not implemented

Claude is not integrated. The interpreter is not a Claude client. Retrieval-augmented generation, embeddings, vector search, fine-tuning, model training, and autonomous retraining are not implemented. Learning signals are evaluation records. They do not update a model.

## Agent 2 — Behavioral Intelligence

This agent watches persisted requirement facts and proposes a next step. It does not infer motivation, change an owner, or send a message.

### Implemented

`detect_conditions` proposes `overdue_requirement` and `blocked_requirement` from the requirement status and due date. A proposal, the human decision, execution, and the measured outcome are separate records.

An authenticated member can approve, reject, or dismiss a proposal. Only an approved proposal can be executed. Execution records that the check ran and measures whether the intended outcome is achieved, not achieved, or unknown. Unknown means the facts needed for the judgment are missing. Execution does not change reminders, assignments, or engagement strategy.

### Planned, and not implemented

Predictive behavioral analysis is not implemented. The application does not identify personal work patterns, organizational bottlenecks, or personalized assistance from historical outcomes. It does not observe communications, score individuals, or change an engagement strategy. Those remain planned, and any future recommendation still requires explicit human approval before it changes how work is assigned or followed up.

## Agent 3 — Evidence Intelligence

This agent reviews evidence submitted for an approved requirement. It recommends. It does not accept evidence, reject evidence, or complete the requirement.

### Implemented

- Evidence metadata is attached to a requirement: description, type, submitter, timestamp, reference, and status.
- An authorized member can create a submission link. The public submission route accepts evidence for that link.
- Private object storage uses an S3-compatible endpoint. The application generates every key, writes one private bucket, and does not return an object URL. Storage credentials are separate from `SUPABASE_SERVICE_ROLE_KEY`. Source-document keys and evidence keys are different shapes, so evidence cleanup does not treat a source document as evidence.
- An authenticated member downloads evidence only after the organization, workflow, requirement, and evidence identifiers agree. The response is an attachment with `X-Content-Type-Options: nosniff`. The storage key stays on the server. On PostgreSQL the application role cannot select `evidence_files.storage_key`. A security-definer locator returns the key only for an active member of the current organization.
- Files stay `unscanned`. The interface says the file has not been checked for malware. There is no scanning step.
- A member starts an assessment. The agent uses the same authorized read. PDF and DOCX use the existing extractor. CSV is read as text without invented page numbers. The model receives the approved requirement and the extracted text, marked as untrusted data. Instructions inside the file cannot approve work or change application rules.
- Findings are grounded after the model returns. An excerpt or page that is not in the extracted text is discarded. A `met` or `partially_met` finding without a grounded excerpt becomes `insufficient_information`. The stored recommendation is derived from the grounded findings. `accept` means the agent recommends acceptance. It does not mean staff accepted the evidence.
- A pending assessment holds a 120-second lease. An expired lease is marked failed with `assessment_expired`, and a retry creates a new revision. A stale worker cannot finish an attempt it no longer owns. Completed and failed assessment rows cannot be updated.
- Staff may accept an `accept` recommendation, reject with a required reason, or override with an explanation only after a completed assessment. If assessment is failed or absent, staff can still download the evidence and record a separate manual decision with an explanation. The reviewer is the JWT subject. Each assessment revision and each decision is kept. Audit events use the existing workflow audit history: `evidence.assessment_started`, `evidence.assessment_completed`, `evidence.assessment_failed`, `evidence.assessment_expired`, `evidence.accepted`, `evidence.rejected`, `evidence.overridden`, and `evidence.manual_decision`.
- Evidence review status, the AI recommendation, the staff decision, and requirement fulfillment stay separate. Uploading or recommending acceptance does not complete the requirement.

### Limitations

The permission model is active organization membership. There is no separate approver role. Any active member can download evidence and record a decision. That limitation is unchanged.

PNG, JPEG, and XLSX evidence can be stored and downloaded. The current extractor does not read them, so assessment records `unsupported_evidence_type` and `needs_human_review`. Some PDFs yield no text. Those assessments fail safely.

Evidence assessment sends extracted text only to `LLM_API_BASE_URL` after checking that the origin is HTTPS, or HTTP on localhost. The earlier document-interpretation client does not apply that same origin check. Assessment prompts are not written to logs by this workflow. A live model is not part of the standard test suite.

Confidence is model-reported certainty about a finding, from 0 to 1. It is not a measured probability.

### Not implemented

Malware scanning, autonomous acceptance, autonomous completion, recognition engines, and live-model evaluation are not implemented.

## Shared principles

These rules apply to every agent.

### Security and tenant isolation

Protected routes require a verified bearer JWT (`RS256` or `ES256`) and `X-Organization-ID`. The header selects a tenant. It grants nothing by itself. The JWT subject must have an active membership in that organization. An inaccessible workflow is `404`.

On PostgreSQL, application statements run as `commitmentops_app` with transaction-local `app.user_id` and `app.organization_id`. That role is not a superuser and does not bypass row-level security. Row-level security is enabled and forced, including on `source_documents`. Request handlers cannot turn it off. Organization and membership bootstrap stays on the migration connection.

People are shared records. They are not given an organization foreign key. A person insert on PostgreSQL is accepted only in a transaction that already references that person from a row the caller can write.

### Provenance and human approval

A requirement records how it was introduced: `organization_template`, `document_explicit`, `ai_inferred`, `user_provided`, or `system_derived`. AI-inferred requirements cannot start as authoritative. Document-explicit candidates are also non-authoritative until a person approves them. The model cannot approve work.

### Audit

A workflow save and its audit event commit in one transaction. API actor references are the verified JWT subject. Audit history is append-only through the repository. It records persistence activity. It is not a tamper-proof security log and it is not evidence of regulatory compliance.

Document intake uses one additional unit of work when several records must agree. `DocumentIntakeService` opens that tenant transaction. Repositories write into the provided session and do not commit it themselves.

- Processing reads the file and calls the language model first. It then commits every new candidate and the processed document status together. A failure rolls that set back. The document is not left processed with only some of its candidates. The model call is not held inside the database transaction. Duplicate detection still skips a candidate the document already has, including on a retry after a failed attempt.
- Approval commits the human decision, its learning signal, the new workflow requirement, that requirement's audit events, and the source-document review event together. If any of those writes fail, the candidate stays unapproved and the workflow gains no requirement. The reviewer is still the verified JWT subject. The model cannot approve a candidate.

A human-added requirement that discovery missed is still saved, then its learning signal is saved. Those two writes are separate.

Discovery decisions and learning signals are separate rows. A later save cannot rewrite them. Assistance proposals likewise keep the proposal, decision, execution, and outcome as separate facts.

### What stays outside the model

Deterministic business rules stay in application code. The model may interpret a document and recommend a candidate. It must not invent an owner, a date, or an evidence expectation to fill a gap, and it must not silently create an organizational requirement.

## Explicitly not implemented

The following are outside the current source tree. Do not describe them as present:

- Claude, or any provider other than the configured OpenAI-compatible chat endpoint
- RAG, embeddings, vector databases, fine-tuning, and model training
- Predictive behavioral analysis and personalized engagement
- Malware scanning and autonomous evidence acceptance
- Document recognition for images and spreadsheets
- Scheduled reports, email delivery, and multiple-approver policies
- Administrative membership management, role-based permissions, and token revocation

Weekly operational reports, monthly management reports, recipient lists, and configurable approval policies remain confirmed future requirements. They are not implied by the current models.
