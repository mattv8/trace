CREATE TABLE oauth_clients (
    id text PRIMARY KEY,
    client_name text NOT NULL,
    redirect_uris_json text NOT NULL,
    created_at bigint NOT NULL
);

CREATE TABLE oauth_grants (
    id text PRIMARY KEY,
    user_id text NOT NULL REFERENCES users,
    client_id text NOT NULL REFERENCES oauth_clients,
    resource text NOT NULL,
    scope text NOT NULL,
    created_at bigint NOT NULL,
    revoked_at bigint
);
CREATE INDEX oauth_grants_by_user ON oauth_grants(user_id);

CREATE TABLE oauth_consent_requests (
    id text PRIMARY KEY,
    user_id text NOT NULL REFERENCES users,
    client_id text NOT NULL REFERENCES oauth_clients,
    redirect_uri text NOT NULL,
    resource text NOT NULL,
    code_challenge text NOT NULL,
    state text,
    token_hash text NOT NULL UNIQUE,
    created_at bigint NOT NULL,
    expires_at bigint NOT NULL,
    consumed_at bigint
);
CREATE INDEX oauth_consents_by_user ON oauth_consent_requests(user_id);

CREATE TABLE oauth_authorization_codes (
    id text PRIMARY KEY,
    grant_id text NOT NULL REFERENCES oauth_grants,
    code_hash text NOT NULL UNIQUE,
    redirect_uri text NOT NULL,
    code_challenge text NOT NULL,
    created_at bigint NOT NULL,
    expires_at bigint NOT NULL,
    consumed_at bigint
);
CREATE INDEX oauth_codes_by_grant ON oauth_authorization_codes(grant_id);

CREATE TABLE oauth_access_tokens (
    id text PRIMARY KEY,
    grant_id text NOT NULL REFERENCES oauth_grants,
    token_hash text NOT NULL UNIQUE,
    created_at bigint NOT NULL,
    expires_at bigint NOT NULL
);
CREATE INDEX oauth_access_by_grant ON oauth_access_tokens(grant_id);

CREATE TABLE oauth_refresh_tokens (
    id text PRIMARY KEY,
    grant_id text NOT NULL REFERENCES oauth_grants,
    token_hash text NOT NULL UNIQUE,
    created_at bigint NOT NULL,
    expires_at bigint NOT NULL,
    consumed_at bigint
);
CREATE INDEX oauth_refresh_by_grant ON oauth_refresh_tokens(grant_id);
