# Cascadia Member Golden Record API

Backend-only reference implementation for the synthetic Cascadia / Atlasyn exports.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
# API_KEY is optional for a no-key demo. Set it to enable API-key authentication.
python -m app.ingest --data-dir ./data --tenant cascadia-demo
uvicorn app.main:app --reload
```

Open `http://localhost:8000/docs`. All protected API calls require `X-Tenant-ID`. `API_KEY` is optional: when unset or empty, API-key authentication is disabled; when set, callers must send the matching `X-API-Key` header. Disabling the key is suitable only for a synthetic-data demo, not real member data. `DATABASE_PATH` selects the SQLite file. The CLI ingests the supplied files on startup; repeating the command is safe.

## API

- `GET /health`, `GET /ready`
- `POST /v1/members/lookup` with `{ "member_id":"..." }` — golden record plus `outreach_eligible`; ID is in the body, not the URL
- `GET /v1/members?care_manager=Chandra%20P.&gap=COL-E` — eligible-only by default; supports `eligible_only=false`, `consent`, `limit`, `offset`
- `POST /v1/outcomes` — `{ "member_id":"...", "outcome":"reached", "idempotency_key":"unique-client-key" }`
- `POST /admin/ingest` — multipart upload of one or more export JSON files
- `GET /admin/status`, `GET /metrics`

## Merge, consent and priority assumptions

The provided metadata defines consent values and deceased-member restrictions, but does not specify a field-by-field source-priority matrix or a separate kickoff policy. Therefore this implementation makes its precedence explicit: the member snapshot is authoritative for member attributes; claims are authoritative only for gap closure when `note=closes_gap`; informational claims never close gaps. A later outcome is stored separately and projected over snapshot `last_contact_*` fields. `revoked`, `unknown`, and any non-null `deceased_date` are excluded from outreach search and cannot receive a new outcome. Lookup-by-ID still returns the record with `outreach_eligible=false` where appropriate. This conservative treatment of `unknown` is a safety assumption, not a claim that metadata explicitly equates unknown with revoked.

## Data issues found and handling

The three member pages contain 112 unique member IDs (50/50/12), with no duplicate IDs across pages. There are 8 claims: 4 `closes_gap` claims and 4 informational claims; all reference an ingested member. Four phone values fail a simple ten-digit validation (including blank, short, and `N/A` values); raw phone text is retained and `phone_valid=false` is exposed. The feed includes 3 deceased members, 10 revoked-consent members, and 23 unknown-consent members. The source includes demographic combinations that may look unusual (for example, sex and measure combinations); these are preserved rather than silently corrected. Unsupported language codes are preserved as received.

## Idempotency and persistence

Each file is SHA-256 fingerprinted per tenant. Replaying identical content is a no-op. Changed files are reprocessed; member rows upsert on `(tenant_id, member_id)`, claims have a deterministic content key, and outreach outcomes have a caller-supplied unique idempotency key. Outcomes and ingest metadata persist in SQLite. Database transactions protect each file ingestion. No member identifiers, names, phone numbers, or outcome notes are written to application logs or URLs. Member-ID lookup uses a POST body rather than a path parameter.

## Architecture note (scaling to 5M records per tenant; 300 words max)

At 5M members per tenant, retain the API contract and tenant-scoped keys but move ingestion behind a durable queue (for example, SQS/Kafka). A scheduler publishes immutable file manifests and bounded batches; workers validate, normalize, deduplicate and write tenant-partitioned staging rows before atomically promoting a completed batch. Use a per-tenant concurrency limit, queue depth and oldest-message-age alarms, bounded worker pools, exponential retry with jitter, and a dead-letter queue for poison records. Backpressure is applied by pausing manifest publication or reducing worker concurrency when database latency, lock contention or queue age crosses thresholds. Bulk upserts and indexes on `(tenant_id, member_id)`, `(tenant_id, care_manager, ...)`, and gap/eligibility filters support lookup paths. For high-volume search, use PostgreSQL (or a distributed SQL store) with tenant-aware partitioning, read replicas and connection pooling; keep outcome writes in a transactional store and publish audit events through an outbox. SQLite is deliberately chosen here for zero-ops local reproducibility and durable single-node transactions, but gives up horizontal write scaling, high concurrent write throughput, managed HA, fine-grained access control and operational observability. It is a demo/development store, not the recommended production store for 5M records.

## What was cut / limitations

No deployed URL or public repository is supplied by this environment; those require a hosting target and Git credentials. Authentication uses a tenant header; API-key authentication is optional and disabled when API_KEY is unset. This no-key mode is demo-only and not production identity federation. No fuzzy identity resolution is attempted: the supplied data has unique member IDs, and merging unrelated people on name/phone would be unsafe. No clinical interpretation beyond the supplied `closes_gap` claim note is performed. A full audit history of every field-level merge, encryption/key management, OAuth/JWT, and a true dead-letter queue are production follow-ups.

## Tests and Docker

```bash
pytest -q

docker build -t cascadia-mdm .
docker run --rm -p 8000:8000 -v cascadia-state:/app/state cascadia-mdm
```

The container ingests the bundled synthetic exports idempotently before starting the API. See `k8s.yaml` for a minimal deployment template.


### Browser-friendly admin status page

`GET /admin/status` can be opened directly in a browser. If `X-Tenant-ID` is not supplied, it uses `DEFAULT_TENANT` (default: `cascadia-demo`). Set `DEFAULT_TENANT` in Render to select the tenant shown on this page. Other API endpoints continue to require `X-Tenant-ID`.
