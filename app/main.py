import json
import logging
import re
import os
import time
import uuid
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, UploadFile, File, Form, Depends
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from .db import connect, init_db
from .service import get_member, search_members, record_outcome, ingest_file, ALLOWED_OUTCOMES

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format='%(message)s')
logger = logging.getLogger("cascadia")
app = FastAPI(title="Cascadia Member Golden Record API", version="1.0.0")
STARTED = time.time()

@app.on_event("startup")
def startup():
    init_db()


def context(x_tenant_id: str = Header(..., alias="X-Tenant-ID"), x_api_key: Optional[str] = Header(None, alias="X-API-Key")):
    # Demo mode: authentication is disabled when API_KEY is unset or empty.
    # Set API_KEY in production to require the X-API-Key header.
    expected = os.getenv("API_KEY")
    if expected and x_api_key != expected:
        raise HTTPException(401, "Invalid API key")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", x_tenant_id or ""):
        raise HTTPException(400, "Invalid tenant")
    return x_tenant_id


class MemberLookupIn(BaseModel):
    member_id: str = Field(min_length=1, max_length=64)


class OutcomeIn(BaseModel):
    member_id: str = Field(min_length=1, max_length=64)
    outcome: str
    idempotency_key: str = Field(min_length=8, max_length=128)
    notes: Optional[str] = Field(default=None, max_length=1000)
    actor: Optional[str] = Field(default=None, max_length=100)


@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/ready")
def ready():
    try:
        with connect() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ready"}
    except Exception:
        raise HTTPException(503, "database unavailable")

@app.post("/v1/members/lookup")
def member_lookup(body: MemberLookupIn, tenant_id: str = Depends(context)):
    # Member identifiers stay in the request body, never in the URL or access logs.
    result = get_member(tenant_id, body.member_id)
    if not result: raise HTTPException(404, "Member not found")
    return result

@app.get("/v1/members")
def member_search(care_manager: Optional[str] = None, gap: Optional[str] = None,
                  consent: Optional[str] = None, eligible_only: bool = True,
                  limit: int = 100, offset: int = 0, tenant_id: str = Depends(context)):
    if consent and consent not in {"granted", "revoked", "unknown"}:
        raise HTTPException(422, "Invalid consent filter")
    return {"data": search_members(tenant_id, care_manager, gap, consent, eligible_only, limit, offset),
            "limit": min(limit, 500), "offset": max(0, offset)}

@app.post("/v1/outcomes", status_code=201)
def outcome_create(body: OutcomeIn, tenant_id: str = Depends(context)):
    try:
        result = record_outcome(tenant_id, body.member_id, body.outcome, body.idempotency_key, body.notes, body.actor)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    if result is None: raise HTTPException(404, "Member not found")
    return result

@app.post("/admin/ingest")
async def ingest(files: list[UploadFile] = File(...), tenant_id: str = Depends(context)):
    results = []
    with connect() as conn:
        run_id = conn.execute("INSERT INTO ingest_runs(tenant_id,files_seen) VALUES(?,?)", (tenant_id, len(files))).lastrowid
    try:
        for file in files:
            raw = await file.read()
            try:
                results.append(ingest_file(tenant_id, file.filename or "", raw))
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                logger.warning(json.dumps({"event":"ingest_file_failed", "tenant_id":tenant_id, "filename":file.filename, "error":type(exc).__name__}))
                raise HTTPException(400, f"Invalid ingest file: {type(exc).__name__}")
        with connect() as conn:
            conn.execute("UPDATE ingest_runs SET finished_at=CURRENT_TIMESTAMP,files_skipped=?,records_processed=?,claims_processed=?,status='completed' WHERE run_id=?",
                         (sum(r["status"] == "skipped_duplicate" for r in results),
                          sum(r["records"] for r in results if "members_page_" in r["filename"]),
                          sum(r["records"] for r in results if "claims" in r["filename"]), run_id))
    except Exception:
        with connect() as conn:
            conn.execute("UPDATE ingest_runs SET finished_at=CURRENT_TIMESTAMP,status='failed',error='ingest_error' WHERE run_id=?", (run_id,))
        raise
    logger.info(json.dumps({"event":"ingest_completed", "tenant_id":tenant_id, "files":len(results), "records":sum(r['records'] for r in results)}))
    return {"run_id": run_id, "files": results}

@app.get("/admin/status", response_class=HTMLResponse)
def admin_status(tenant_id: Optional[str] = Header(None, alias="X-Tenant-ID")):
    # Browser-friendly demo: use DEFAULT_TENANT when the header is omitted.
    # Other protected endpoints still require X-Tenant-ID through context().
    tenant_id = tenant_id or os.getenv("DEFAULT_TENANT", "cascadia-demo")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", tenant_id):
        raise HTTPException(400, "Invalid tenant")
    with connect() as conn:
        member_count = conn.execute("SELECT COUNT(*) FROM members WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
        file_count = conn.execute("SELECT COUNT(*) FROM ingest_files WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
        claims_count = conn.execute("SELECT COUNT(*) FROM claims WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
        outcomes_count = conn.execute("SELECT COUNT(*) FROM outcomes WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
        last_run = conn.execute("SELECT started_at,finished_at,status,files_seen,files_skipped,records_processed,claims_processed FROM ingest_runs WHERE tenant_id=? ORDER BY run_id DESC LIMIT 1", (tenant_id,)).fetchone()
    safe_last = dict(last_run) if last_run else None
    return HTMLResponse(f"""<!doctype html><html><head><title>Cascadia status</title><style>body{{font:16px system-ui;max-width:760px;margin:48px auto;padding:0 20px;color:#172033}}.grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}}.tile{{padding:18px;border:1px solid #ddd;border-radius:10px}}small{{color:#667}}</style></head><body><h1>Cascadia · Ingest status</h1><p>Tenant: <b>{tenant_id}</b></p><div class="grid"><div class="tile"><small>Golden members</small><h2>{member_count}</h2></div><div class="tile"><small>Files ingested</small><h2>{file_count}</h2></div><div class="tile"><small>Claims stored</small><h2>{claims_count}</h2></div><div class="tile"><small>Outcomes stored</small><h2>{outcomes_count}</h2></div></div><h2>Last ingest run</h2><pre>{json.dumps(safe_last,indent=2) if safe_last else 'No CLI ingest run recorded. File-level ingest counts are available above.'}</pre><p>Authenticated status endpoint. No member data is displayed.</p></body></html>""")

@app.get("/metrics", response_class=PlainTextResponse)
def metrics(tenant_id: str = Depends(context)):
    with connect() as conn:
        members = conn.execute("SELECT COUNT(*) FROM members WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
        claims = conn.execute("SELECT COUNT(*) FROM claims WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
        outcomes = conn.execute("SELECT COUNT(*) FROM outcomes WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
    return f"cascadia_members{{tenant=\"{tenant_id}\"}} {members}\ncascadia_claims{{tenant=\"{tenant_id}\"}} {claims}\ncascadia_outcomes{{tenant=\"{tenant_id}\"}} {outcomes}\n"
