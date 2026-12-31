import pytest

from tracecad.cli import example
from tracecad.identity.context import Principal, bind
from tracecad.identity.db import connect, now
from tracecad.identity.scoped_store import ScopedStore
from tracecad.store import Store


def test_local_and_anonymous_scoped_access(tmp_path):
    from tracecad.identity.batch_access import check

    check(Store(tmp_path), "local")
    with pytest.raises(PermissionError):
        check(ScopedStore(Store(tmp_path)), "local")


def test_hosted_access_tracks_grant_user_and_effective_role(identity_db, tmp_path):
    from tracecad.identity.batch_access import check

    timestamp = now()
    with connect(identity_db, write=True) as conn:
        for user in ("owner", "editor", "other"):
            conn.execute(
                """INSERT INTO users (id,email,email_normalized,display_name,password_hash,
                   site_role,status,created_at,updated_at)
                   VALUES (%s,%s,%s,%s,'hash','member','active',%s,%s)""",
                (user, f"{user}@example.com", f"{user}@example.com", user, timestamp, timestamp),
            )
        conn.execute("INSERT INTO oauth_clients VALUES ('client','Client','[]',%s)", (timestamp,))
        conn.execute(
            "INSERT INTO oauth_grants VALUES ('grant','editor','client','https://localhost/mcp','mcp',%s,NULL)",
            (timestamp,),
        )
        conn.execute(
            "INSERT INTO oauth_grants VALUES ('other-grant','other','client','https://localhost/mcp','mcp',%s,NULL)",
            (timestamp,),
        )
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web")):
        store.save(example("led-circuit"), None)
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE projects SET general_access='editor' WHERE slug='led-circuit'")
    with bind(Principal(identity_db, "editor", "member", "mcp")), pytest.raises(PermissionError):
        check(store, "led-circuit")
    with bind(Principal(identity_db, "editor", "member", "unknown", grant_id="grant")), pytest.raises(PermissionError):
        check(store, "led-circuit")
    principal = Principal(identity_db, "editor", "member", "mcp", grant_id="grant")
    with bind(Principal(identity_db, "other", "member", "mcp", grant_id="other-grant")):
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE projects SET general_access='private' WHERE slug='led-circuit'")
        with pytest.raises(FileNotFoundError):
            check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE projects SET general_access='editor' WHERE slug='led-circuit'")
    with bind(principal):
        check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE projects SET general_access='viewer' WHERE slug='led-circuit'")
        with pytest.raises(PermissionError):
            check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE projects SET general_access='editor' WHERE slug='led-circuit'")
            conn.execute("UPDATE oauth_grants SET revoked_at=%s WHERE id='grant'", (now(),))
        with pytest.raises(PermissionError):
            check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE oauth_grants SET revoked_at=NULL, user_id='other' WHERE id='grant'")
        with pytest.raises(PermissionError):
            check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE oauth_grants SET user_id='editor' WHERE id='grant'")
            conn.execute("UPDATE users SET status='disabled' WHERE id='editor'")
        with pytest.raises(PermissionError):
            check(store, "led-circuit")


def test_web_session_is_rechecked(identity_db, tmp_path):
    from tracecad.identity.batch_access import check

    timestamp = now()
    with connect(identity_db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id,email,email_normalized,display_name,password_hash,
               site_role,status,created_at,updated_at)
               VALUES ('owner','owner@example.com','owner@example.com','Owner','hash',
                       'member','active',%s,%s)""",
            (timestamp, timestamp),
        )
        conn.execute(
            """INSERT INTO sessions (id,user_id,token_hash,created_at,last_seen_at,expires_at)
               VALUES ('session','owner','hash',%s,%s,%s)""",
            (timestamp, timestamp, timestamp + 3600),
        )
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web", session_id="session")):
        store.save(example("led-circuit"), None)
        check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE sessions SET expires_at=%s WHERE id='session'", (timestamp - 1,))
        with pytest.raises(PermissionError):
            check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute(
                "UPDATE sessions SET expires_at=%s, last_seen_at=%s WHERE id='session'",
                (timestamp + 3600, 0),
            )
        with pytest.raises(PermissionError):
            check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE sessions SET last_seen_at=%s WHERE id='session'", (timestamp,))
        check(store, "led-circuit")
        with connect(identity_db, write=True) as conn:
            conn.execute("UPDATE sessions SET revoked_at=%s WHERE id='session'", (now(),))
        with pytest.raises(PermissionError):
            check(store, "led-circuit")
