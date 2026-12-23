ALTER TABLE users
    ALTER COLUMN password_hash DROP NOT NULL,
    ADD COLUMN github_id text UNIQUE,
    ADD COLUMN github_login text,
    ADD CHECK ((github_id IS NULL) = (github_login IS NULL)),
    ADD CHECK (password_hash IS NOT NULL OR github_id IS NOT NULL);

ALTER TABLE sessions ADD COLUMN github_verified_at bigint;

CREATE TABLE github_requests (
    id text PRIMARY KEY,
    github_id text NOT NULL UNIQUE,
    login text NOT NULL,
    email text NOT NULL,
    created_at bigint NOT NULL,
    status text NOT NULL CHECK (status IN ('waiting', 'rejected'))
);

CREATE TABLE github_states (
    state_hash text PRIMARY KEY,
    browser_hash text NOT NULL,
    sequence bigint GENERATED ALWAYS AS IDENTITY,
    verifier text NOT NULL,
    intent text NOT NULL CHECK (intent IN ('login', 'link', 'verify')),
    session_id text REFERENCES sessions(id) ON DELETE CASCADE,
    authorize text NOT NULL,
    expires_at bigint NOT NULL,
    CHECK ((intent = 'login') = (session_id IS NULL))
);
CREATE INDEX github_states_expiry ON github_states (expires_at);
CREATE INDEX github_login_order ON github_states (sequence) WHERE intent='login';
