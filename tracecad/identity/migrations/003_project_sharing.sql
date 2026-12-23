ALTER TABLE projects
    ADD COLUMN general_access text NOT NULL DEFAULT 'private'
    CHECK (general_access IN ('private', 'viewer', 'editor'));
