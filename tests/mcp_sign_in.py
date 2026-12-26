"""Create an already authorized MCP client for tests not about signing in."""

import secrets

from tracecad.identity import auth, oauth
from tracecad.identity.db import connect, now, uid


def access_token(db: str, user_id: str, client: str = "Agent App") -> str:
    token = secrets.token_urlsafe(32)
    client_id, grant_id, token_id = uid(), uid(), uid()
    timestamp = now()
    with connect(db, write=True) as conn:
        conn.execute("INSERT INTO oauth_clients VALUES (%s,%s,%s,%s)", (client_id, client, "[]", timestamp))
        conn.execute("INSERT INTO oauth_grants VALUES (%s,%s,%s,%s,%s,%s,NULL)",
                     (grant_id, user_id, client_id, f"{oauth.public_origin()}/mcp", "mcp", timestamp))
        conn.execute("INSERT INTO oauth_access_tokens VALUES (%s,%s,%s,%s,%s)",
                     (token_id, grant_id, auth.digest(token), timestamp, timestamp + 3600))
    return token
