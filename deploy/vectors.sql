-- Bootstrap once with an administrator in a dedicated database.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS reporelay_vectors (
    namespace text NOT NULL,
    doc text NOT NULL,
    embedding vector NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (namespace, doc)
);
