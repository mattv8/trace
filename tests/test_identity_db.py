from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest


def test_migration_serializes_and_detects_drift(empty_identity_db):
    from tracecad.identity.db import check, connect, migrate

    with pytest.raises(psycopg.Error):
        check(empty_identity_db)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(migrate, [empty_identity_db] * 2))
    check(empty_identity_db)
    with connect(empty_identity_db, write=True) as conn:
        conn.execute("UPDATE schema_migrations SET checksum = 'different'")
    for operation in (check, migrate):
        with pytest.raises(psycopg.Error):
            operation(empty_identity_db)


def test_orphan_project_rejected_and_transaction_rolled_back(identity_db):
    from tracecad.identity.db import audit, connect

    with pytest.raises(psycopg.errors.ForeignKeyViolation), connect(identity_db, write=True) as conn:
        audit(conn, None, "test")
        conn.execute("INSERT INTO projects VALUES ('a','test','unknown','active',0,0,NULL)")
    with connect(identity_db) as conn:
        assert not conn.execute("SELECT * FROM audit_events").fetchall()
