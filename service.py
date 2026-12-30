import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from .db import connect, init_db

ALLOWED_OUTCOMES = {"reached", "no_answer", "voicemail", "wrong_number", "declined", "scheduled", "completed"}
VALID_LANGUAGES = {"en", "es", "ht", "vi", "zh"}


def _phone_valid(phone: Any) -> bool:
    if not isinstance(phone, str):
        return False
    digits = re.sub(r"\D", "", phone)
    return len(digits) == 10 and phone.strip().lower() not in {"n/a", "na", "none"}


def _member_payload(m: dict) -> dict:
    consent = m.get("outreach_consent") if m.get("outreach_consent") in {"granted", "revoked", "unknown"} else "unknown"
    gaps = sorted(set(g for g in (m.get("open_gaps") or []) if isinstance(g, str)))
    return {
        "member_id": str(m["member_id"]).strip(),
        "first_name": m.get("first_name"), "last_name": m.get("last_name"),
        "sex": m.get("sex"), "birth_year": m.get("birth_year"),
        "preferred_language": m.get("preferred_language"), "phone": m.get("phone"),
        "phone_valid": int(_phone_valid(m.get("phone"))),
        "care_manager": m.get("care_manager"), "risk_score": m.get("risk_score"),
        "open_gaps": gaps, "last_contact_at": m.get("last_contact_at"),
        "last_contact_outcome": m.get("last_contact_outcome"),
        "outreach_consent": consent, "deceased_date": m.get("deceased_date"),
    }


def _file_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def ingest_file(tenant_id: str, filename: str, raw: bytes, db_path=None) -> dict:
    """Atomically ingest one member page or claims feed; content hash makes replay a no-op."""
    init_db(db_path)
    digest = _file_hash(raw)
    payload = json.loads(raw)
    with connect(db_path) as conn:
        existing = conn.execute("SELECT record_count FROM ingest_files WHERE tenant_id=? AND sha256=?", (tenant_id, digest)).fetchone()
        if existing:
            return {"filename": filename, "status": "skipped_duplicate", "records": existing["record_count"], "sha256": digest}

        if filename.startswith("members_page_"):
            records = payload.get("data", [])
            count = 0
            for raw_member in records:
                m = _member_payload(raw_member)
                if not m["member_id"]:
                    continue
                # Snapshot fields are authoritative for member attributes. Outreach outcomes
                # are stored separately and projected at read time, so replays cannot erase them.
                cols = list(m.keys())
                vals = [json.dumps(m[c]) if c == "open_gaps" else m[c] for c in cols]
                updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != "member_id")
                conn.execute(
                    f"INSERT INTO members(tenant_id,{','.join(cols)}) VALUES(?,{','.join('?' for _ in cols)}) "
                    f"ON CONFLICT(tenant_id,member_id) DO UPDATE SET {updates}, source_updated_at=CURRENT_TIMESTAMP",
                    [tenant_id, *vals],
                )
                # Claims may arrive before the member page, or the page may be refreshed.
                # Reapply the complete stored close-gap claim set after every source upsert.
                close_codes = conn.execute(
                    "SELECT DISTINCT code FROM claims WHERE tenant_id=? AND member_id=? AND note='closes_gap'",
                    (tenant_id, m["member_id"]),
                ).fetchall()
                if close_codes:
                    gaps = set(m["open_gaps"])
                    gaps.difference_update(r["code"] for r in close_codes)
                    conn.execute("UPDATE members SET open_gaps=? WHERE tenant_id=? AND member_id=?",
                                 (json.dumps(sorted(gaps)), tenant_id, m["member_id"]))
                count += 1
        elif filename == "recent_claims.json" or "claims" in filename:
            records = payload.get("data", [])
            count = 0
            for claim in records:
                canonical = json.dumps(claim, sort_keys=True, separators=(",", ":"))
                key = hashlib.sha256(canonical.encode()).hexdigest()
                conn.execute("INSERT OR IGNORE INTO claims(tenant_id,claim_key,member_id,code,service_date,received_date,note) VALUES(?,?,?,?,?,?,?)",
                             (tenant_id, key, claim["member_id"], claim["code"], claim.get("service_date"), claim.get("received_date"), claim.get("note")))
                if claim.get("note") == "closes_gap":
                    row = conn.execute("SELECT open_gaps FROM members WHERE tenant_id=? AND member_id=?", (tenant_id, claim["member_id"])).fetchone()
                    if row:
                        gaps = set(json.loads(row["open_gaps"]))
                        gaps.discard(claim["code"])
                        conn.execute("UPDATE members SET open_gaps=? WHERE tenant_id=? AND member_id=?", (json.dumps(sorted(gaps)), tenant_id, claim["member_id"]))
                count += 1
        else:
            raise ValueError("Unsupported file. Expected members_page_N.json or recent_claims.json")
        conn.execute("INSERT INTO ingest_files(tenant_id,sha256,filename,record_count,status) VALUES(?,?,?,?,?)",
                     (tenant_id, digest, filename, count, "completed"))
    return {"filename": filename, "status": "ingested", "records": count, "sha256": digest}


def ingest_directory(tenant_id: str, data_dir: str, db_path=None) -> dict:
    import glob, os
    files = sorted(glob.glob(os.path.join(data_dir, "members_page_*.json"))) + sorted(glob.glob(os.path.join(data_dir, "recent_claims.json")))
    init_db(db_path)
    with connect(db_path) as conn:
        cur = conn.execute("INSERT INTO ingest_runs(tenant_id,files_seen) VALUES(?,?)", (tenant_id, len(files)))
        run_id = cur.lastrowid
    results = []
    try:
        for path in files:
            with open(path, "rb") as f:
                results.append(ingest_file(tenant_id, os.path.basename(path), f.read(), db_path))
        with connect(db_path) as conn:
            conn.execute("UPDATE ingest_runs SET finished_at=CURRENT_TIMESTAMP,files_skipped=?,records_processed=?,claims_processed=?,status='completed' WHERE run_id=?",
                         (sum(r["status"] == "skipped_duplicate" for r in results),
                          sum(r["records"] for r in results if "members_page_" in r["filename"]),
                          sum(r["records"] for r in results if "claims" in r["filename"]), run_id))
    except Exception as exc:
        with connect(db_path) as conn:
            conn.execute("UPDATE ingest_runs SET finished_at=CURRENT_TIMESTAMP,status='failed',error=? WHERE run_id=?", (type(exc).__name__, run_id))
        raise
    return {"run_id": run_id, "files": results}


def _row_to_member(row, latest_outcome=None):
    d = dict(row)
    d["open_gaps"] = json.loads(d["open_gaps"])
    d["phone_valid"] = bool(d["phone_valid"])
    if latest_outcome:
        d["last_contact_at"] = latest_outcome["occurred_at"]
        d["last_contact_outcome"] = latest_outcome["outcome"]
    d["outreach_eligible"] = d["outreach_consent"] == "granted" and not d["deceased_date"]
    d.pop("tenant_id", None)
    d.pop("source_updated_at", None)
    return d


def get_member(tenant_id: str, member_id: str, db_path=None):
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM members WHERE tenant_id=? AND member_id=?", (tenant_id, member_id)).fetchone()
        if not row: return None
        latest = conn.execute("SELECT outcome,occurred_at FROM outcomes WHERE tenant_id=? AND member_id=? ORDER BY occurred_at DESC,outcome_id DESC LIMIT 1", (tenant_id, member_id)).fetchone()
        return _row_to_member(row, latest)


def search_members(tenant_id: str, care_manager=None, gap=None, consent=None, eligible_only=True, limit=100, offset=0, db_path=None):
    clauses, args = ["tenant_id=?"], [tenant_id]
    if care_manager:
        clauses.append("LOWER(care_manager)=LOWER(?)"); args.append(care_manager)
    if gap:
        clauses.append("EXISTS (SELECT 1 FROM json_each(members.open_gaps) WHERE value=?)"); args.append(gap)
    if consent:
        clauses.append("outreach_consent=?"); args.append(consent)
    if eligible_only:
        clauses.extend(["outreach_consent='granted'", "deceased_date IS NULL"])
    args += [max(1, min(limit, 500)), max(0, offset)]
    with connect(db_path) as conn:
        rows = conn.execute(f"SELECT * FROM members WHERE {' AND '.join(clauses)} ORDER BY risk_score DESC,member_id LIMIT ? OFFSET ?", args).fetchall()
        result = []
        for row in rows:
            latest = conn.execute("SELECT outcome,occurred_at FROM outcomes WHERE tenant_id=? AND member_id=? ORDER BY occurred_at DESC,outcome_id DESC LIMIT 1", (tenant_id, row["member_id"])).fetchone()
            result.append(_row_to_member(row, latest))
        return result


def record_outcome(tenant_id: str, member_id: str, outcome: str, idempotency_key: str, notes=None, actor=None, db_path=None):
    if outcome not in ALLOWED_OUTCOMES:
        raise ValueError("Unsupported outcome")
    with connect(db_path) as conn:
        member = conn.execute("SELECT outreach_consent,deceased_date FROM members WHERE tenant_id=? AND member_id=?", (tenant_id, member_id)).fetchone()
        if not member: return None
        if member["outreach_consent"] != "granted" or member["deceased_date"]:
            raise PermissionError("Outreach outcome cannot be recorded for a member who is not contact-eligible")
        oid = str(uuid.uuid4())
        conn.execute("INSERT OR IGNORE INTO outcomes(tenant_id,outcome_id,idempotency_key,member_id,outcome,notes,actor) VALUES(?,?,?,?,?,?,?)",
                     (tenant_id, oid, idempotency_key, member_id, outcome, notes, actor))
        row = conn.execute("SELECT outcome_id,member_id,outcome,notes,actor,occurred_at FROM outcomes WHERE tenant_id=? AND idempotency_key=?", (tenant_id, idempotency_key)).fetchone()
        if row["member_id"] != member_id:
            raise ValueError("Idempotency key was already used for another member")
        return dict(row)
