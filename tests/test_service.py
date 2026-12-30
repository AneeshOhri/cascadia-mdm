import json
from pathlib import Path
from app.db import init_db
from app.service import ingest_file, get_member, search_members, record_outcome

DATA = Path(__file__).parents[1] / "data"

def test_ingest_is_idempotent_and_claims_close_only_matching_gap(tmp_path):
    db = str(tmp_path / "test.db")
    init_db(db)
    for name in ("members_page_1.json", "members_page_2.json", "members_page_3.json", "recent_claims.json"):
        raw = (DATA / name).read_bytes()
        first = ingest_file("tenant-a", name, raw, db)
        second = ingest_file("tenant-a", name, raw, db)
        assert first["status"] == "ingested"
        assert second["status"] == "skipped_duplicate"
    member = get_member("tenant-a", "SYN-M-376406", db)
    assert "COL-E" not in member["open_gaps"]
    info_only = get_member("tenant-a", "SYN-M-628619", db)
    assert info_only is not None
    assert info_only["open_gaps"] == ["BCS-E"]
    assert len(search_members("tenant-a", eligible_only=False, limit=500, db_path=db)) == 112
    assert get_member("tenant-b", "SYN-M-376406", db) is None

def test_outcomes_persist_and_are_idempotent(tmp_path):
    db = str(tmp_path / "test.db")
    ingest_file("t", "members_page_1.json", (DATA / "members_page_1.json").read_bytes(), db)
    first = record_outcome("t", "SYN-M-274760", "reached", "request-key-0001", db_path=db)
    second = record_outcome("t", "SYN-M-274760", "reached", "request-key-0001", db_path=db)
    assert first["outcome_id"] == second["outcome_id"]
    assert get_member("t", "SYN-M-274760", db)["last_contact_outcome"] == "reached"

def test_consent_and_deceased_block_outcomes(tmp_path):
    db = str(tmp_path / "test.db")
    for name in ("members_page_1.json", "members_page_2.json", "members_page_3.json"):
        ingest_file("t", name, (DATA / name).read_bytes(), db)
    import pytest
    with pytest.raises(PermissionError):
        record_outcome("t", "SYN-M-921488", "reached", "blocked-key-01", db_path=db)

def test_claim_before_member_page_is_applied_when_member_arrives(tmp_path):
    db = str(tmp_path / "test.db")
    claims = (DATA / "recent_claims.json").read_bytes()
    ingest_file("t", "recent_claims.json", claims, db)
    ingest_file("t", "members_page_1.json", (DATA / "members_page_1.json").read_bytes(), db)
    member = get_member("t", "SYN-M-376406", db)
    assert "COL-E" not in member["open_gaps"]
