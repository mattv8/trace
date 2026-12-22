CREATE TABLE users (
    id text PRIMARY KEY,
    email text NOT NULL,
    email_normalized text NOT NULL UNIQUE,
    display_name text NOT NULL,
    password_hash text NOT NULL,
    site_role text NOT NULL CHECK (site_role IN ('member', 'admin')),
    status text NOT NULL CHECK (status IN ('active', 'disabled')),
    created_at bigint NOT NULL,
    updated_at bigint NOT NULL,
    last_login_at bigint,
    disabled_at bigint
);

CREATE TABLE sessions (
    id text PRIMARY KEY,
    user_id text NOT NULL REFERENCES users,
    token_hash text NOT NULL UNIQUE,
    created_at bigint NOT NULL,
    last_seen_at bigint NOT NULL,
    expires_at bigint NOT NULL,
    revoked_at bigint
);
CREATE INDEX sessions_by_user ON sessions(user_id);

CREATE TABLE invitations (
    id text PRIMARY KEY,
    email_normalized text NOT NULL,
    token_hash text NOT NULL UNIQUE,
    created_by text NOT NULL REFERENCES users,
    created_at bigint NOT NULL,
    expires_at bigint NOT NULL,
    accepted_at bigint,
    accepted_by text REFERENCES users,
    revoked_at bigint
);

CREATE TABLE password_resets (
    id text PRIMARY KEY,
    user_id text NOT NULL REFERENCES users,
    token_hash text NOT NULL UNIQUE,
    issued_by text REFERENCES users,
    created_at bigint NOT NULL,
    expires_at bigint NOT NULL,
    used_at bigint,
    revoked_at bigint
);

CREATE TABLE api_tokens (
    id text PRIMARY KEY,
    user_id text NOT NULL REFERENCES users,
    name text NOT NULL,
    token_prefix text NOT NULL,
    token_hash text NOT NULL UNIQUE,
    created_at bigint NOT NULL,
    expires_at bigint,
    last_used_at bigint,
    revoked_at bigint
);
CREATE INDEX tokens_by_user ON api_tokens(user_id);

CREATE TABLE projects (
    id text PRIMARY KEY,
    slug text NOT NULL UNIQUE,
    owner_id text NOT NULL REFERENCES users,
    state text NOT NULL CHECK (state IN ('provisioning','active','archived')),
    created_at bigint NOT NULL,
    updated_at bigint NOT NULL,
    archived_at bigint
);
CREATE INDEX projects_by_owner ON projects(owner_id);

CREATE TABLE project_members (
    project_id text NOT NULL REFERENCES projects,
    user_id text NOT NULL REFERENCES users,
    role text NOT NULL CHECK (role IN ('viewer','editor')),
    granted_by text NOT NULL REFERENCES users,
    created_at bigint NOT NULL,
    updated_at bigint NOT NULL,
    PRIMARY KEY (project_id, user_id)
);
CREATE INDEX shares_by_user ON project_members(user_id);

CREATE TABLE revision_authors (
    project_id text NOT NULL REFERENCES projects,
    revision_id text NOT NULL,
    user_id text NOT NULL REFERENCES users,
    source text NOT NULL,
    created_at bigint NOT NULL,
    PRIMARY KEY (project_id, revision_id)
);

CREATE TABLE audit_events (
    id text PRIMARY KEY,
    actor_user_id text REFERENCES users,
    project_id text REFERENCES projects,
    action text NOT NULL,
    target_type text,
    target_id text,
    source text NOT NULL,
    outcome text NOT NULL,
    created_at bigint NOT NULL,
    metadata_json jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX audit_by_time ON audit_events(created_at DESC);
CREATE INDEX audit_by_target ON audit_events(target_id, action, created_at DESC);

CREATE TABLE job_usage (
    id text PRIMARY KEY,
    job_kind text NOT NULL,
    job_id text NOT NULL,
    project_id text NOT NULL REFERENCES projects,
    user_id text NOT NULL REFERENCES users,
    submitted_at bigint NOT NULL,
    started_at bigint,
    finished_at bigint,
    status text NOT NULL,
    duration_ms bigint,
    artifact_bytes bigint,
    UNIQUE (job_kind, job_id)
);
CREATE INDEX jobs_by_user ON job_usage(user_id, submitted_at);

CREATE TABLE storage_usage (
    project_id text PRIMARY KEY REFERENCES projects,
    measured_at bigint NOT NULL,
    total_bytes bigint NOT NULL,
    revision_count bigint NOT NULL,
    artifact_count bigint NOT NULL
);
