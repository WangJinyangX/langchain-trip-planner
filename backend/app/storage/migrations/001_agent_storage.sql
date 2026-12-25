-- Agent storage schema v1. Run only in the separately provisioned Agent database.
-- The migration role creates public.vector and agent_storage.*; the runtime role
-- receives only the required schema/table/sequence privileges. No business DB
-- schema or Docker state is modified by this migration.
CREATE TABLE agent_storage.schema_migration (
    version integer PRIMARY KEY CHECK (version >= 1),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE agent_storage.dataset (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    dataset_id text NOT NULL UNIQUE CHECK (length(dataset_id) > 0),
    schema_version integer NOT NULL CHECK (schema_version >= 1),
    mutation_revision bigint NOT NULL DEFAULT 0 CHECK (mutation_revision >= 0),
    enrollment_state text NOT NULL CHECK (enrollment_state IN ('fresh_ready','legacy_pending','legacy_verified')),
    source_manifest_sha256 text CHECK (source_manifest_sha256 IS NULL OR source_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    CHECK ((enrollment_state='legacy_verified') = (source_manifest_sha256 IS NOT NULL))
);

CREATE TABLE agent_storage.index_generation (
    generation_id text NOT NULL CHECK (length(generation_id) BETWEEN 1 AND 256),
    family text NOT NULL CHECK (family IN ('trip_knowledge', 'trip_history')),
    collection_name text NOT NULL CHECK (length(collection_name) > 0),
    dataset_id text NOT NULL REFERENCES agent_storage.dataset(dataset_id),
    embedding_identity jsonb NOT NULL CHECK (jsonb_typeof(embedding_identity) = 'object'),
    embedding_key text NOT NULL CHECK (embedding_key ~ '^[0-9a-f]{64}$'),
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 3072),
    metric text NOT NULL CHECK (metric IN ('l2', 'cosine', 'ip')),
    state text NOT NULL CHECK (state IN ('building', 'ready', 'active', 'retained', 'abandoned')),
    source_fingerprint text CHECK (source_fingerprint IS NULL OR source_fingerprint ~ '^[0-9a-f]{64}$'),
    source_revision text,
    base_dataset_revision bigint NOT NULL CHECK (base_dataset_revision >= 0),
    manifest_sha256 text CHECK (manifest_sha256 IS NULL OR manifest_sha256 ~ '^[0-9a-f]{64}$'),
    ordered_manifest_sha256 text CHECK (ordered_manifest_sha256 IS NULL OR ordered_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    expected_count bigint CHECK (expected_count IS NULL OR expected_count >= 0),
    write_offset bigint NOT NULL DEFAULT 0 CHECK (write_offset >= 0),
    mutation_revision bigint NOT NULL DEFAULT 0 CHECK (mutation_revision >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (generation_id, family),
    UNIQUE (family, collection_name),
    UNIQUE (generation_id, family, dimensions),
    CHECK (expected_count IS NULL OR write_offset <= expected_count)
);

CREATE TABLE agent_storage.active_index (
    family text PRIMARY KEY CHECK (family IN ('trip_knowledge', 'trip_history')),
    generation_id text NOT NULL,
    activated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (generation_id, family) REFERENCES agent_storage.index_generation (generation_id, family)
);

CREATE TABLE agent_storage.index_chunk (
    generation_id text NOT NULL,
    family text NOT NULL,
    dimensions integer NOT NULL,
    vector_id text NOT NULL CHECK (length(vector_id) BETWEEN 1 AND 1024),
    ordinal bigint NOT NULL CHECK (ordinal >= 1),
    content text NOT NULL,
    metadata jsonb NOT NULL CHECK (jsonb_typeof(metadata) = 'object'),
    metadata_canonical bytea NOT NULL CHECK (octet_length(metadata_canonical) > 1),
    history_user_id bigint,
    history_record_id bigint,
    embedding public.vector NOT NULL,
    embedding_fp32_sha256 text NOT NULL CHECK (embedding_fp32_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (generation_id, family, vector_id),
    UNIQUE (generation_id, family, ordinal),
    FOREIGN KEY (generation_id, family, dimensions)
      REFERENCES agent_storage.index_generation (generation_id, family, dimensions) ON DELETE CASCADE,
    CHECK (public.vector_dims(embedding) = dimensions),
    CHECK (metadata = convert_from(metadata_canonical, 'UTF8')::jsonb),
    CHECK ((history_user_id IS NULL AND history_record_id IS NULL) OR
           (history_user_id IS NOT NULL AND history_record_id IS NOT NULL AND
            history_user_id > 0 AND history_record_id > 0)),
    CHECK (family <> 'trip_knowledge' OR
           (history_user_id IS NULL AND history_record_id IS NULL AND
            NOT (metadata ? 'user_id') AND NOT (metadata ? 'record_id'))),
    CHECK (history_user_id IS NULL OR
           (metadata @> jsonb_build_object('user_id', history_user_id, 'record_id', history_record_id)
            AND json_typeof((convert_from(metadata_canonical, 'UTF8')::json)->'user_id') = 'number'
            AND json_typeof((convert_from(metadata_canonical, 'UTF8')::json)->'record_id') = 'number'
            AND (convert_from(metadata_canonical, 'UTF8')::json)->>'user_id' = history_user_id::text
            AND (convert_from(metadata_canonical, 'UTF8')::json)->>'record_id' = history_record_id::text))
);

-- Equality predicates use bound JSONB containment. This retains the distinction
-- between numeric tenant IDs and strings without unsafe cast/coercion rules.
CREATE INDEX index_chunk_metadata_idx ON agent_storage.index_chunk USING gin (metadata jsonb_path_ops);
-- Only explicitly validated integer tenant identities are eligible for history reads.
-- Legacy missing/non-integer identities remain stored but cannot be selected for a user.
CREATE INDEX index_chunk_history_scope_idx ON agent_storage.index_chunk (history_user_id, history_record_id)
    WHERE family = 'trip_history' AND history_user_id IS NOT NULL;

-- Exact full-precision vector ordering is intentional. The current 3072-dimension
-- embedding space exceeds pgvector's ordinary vector ANN index limit. Any future
-- approximate index requires separate effectiveness and performance validation.

CREATE TABLE agent_storage.index_command (
    identity text PRIMARY KEY CHECK (length(identity) > 0),
    version bigint NOT NULL CHECK (version >= 1),
    complete boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Retain erasures independently from import and generation lifecycles.
-- History job versions are not record versions; such an erased identity must
-- never re-enter a staged backup. Public documents can be republished only
-- with a strictly newer authoritative document version.
CREATE TABLE agent_storage.index_erasure (
    identity text PRIMARY KEY REFERENCES agent_storage.index_command(identity),
    version bigint NOT NULL CHECK (version >= 1),
    reason text NOT NULL DEFAULT 'versioned_command' CHECK (reason IN ('versioned_command','legacy_authoritative_absence')),
    erased_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE agent_storage.legacy_import (
    import_id text PRIMARY KEY CHECK (length(import_id) > 0),
    dataset_id text NOT NULL REFERENCES agent_storage.dataset(dataset_id),
    manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    state text NOT NULL CHECK (state IN ('staging', 'verified', 'activated', 'aborted')),
    manifest jsonb NOT NULL CHECK (jsonb_typeof(manifest) = 'object'),
    manifest_canonical bytea NOT NULL CHECK (manifest = convert_from(manifest_canonical, 'UTF8')::jsonb),
    started_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (dataset_id, manifest_sha256)
);

-- A migration receipt is an explicit independent final reconciliation, not
-- something the Agent runtime can create. It is recorded only after all old
-- persistent data and index/accounting ledgers are verified.
CREATE TABLE agent_storage.legacy_migration_receipt (
    import_id text PRIMARY KEY REFERENCES agent_storage.legacy_import(import_id),
    source_manifest_sha256 text NOT NULL CHECK (source_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    receipt_sha256 text NOT NULL CHECK (receipt_sha256 ~ '^[0-9a-f]{64}$'),
    receipt_canonical bytea NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE agent_storage.budget_campaign (
    campaign_id text PRIMARY KEY CHECK (length(campaign_id) > 0),
    limits jsonb NOT NULL CHECK (jsonb_typeof(limits) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE agent_storage.budget_counter (
    campaign_id text NOT NULL REFERENCES agent_storage.budget_campaign(campaign_id),
    kind text NOT NULL CHECK (kind IN ('text', 'vision', 'embedding', 'amap')),
    used bigint NOT NULL CHECK (used >= 0),
    call_limit bigint NOT NULL CHECK (call_limit >= 0),
    PRIMARY KEY (campaign_id, kind),
    CHECK (used <= call_limit)
);

CREATE TABLE agent_storage.eval_campaign (
    campaign_id text PRIMARY KEY CHECK (length(campaign_id) > 0),
    rate_card_sha256 text NOT NULL CHECK (rate_card_sha256 ~ '^[0-9a-f]{64}$'),
    as_of date NOT NULL,
    cost_limit_nano bigint NOT NULL CHECK (cost_limit_nano >= 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE agent_storage.eval_request (
    campaign_id text NOT NULL REFERENCES agent_storage.eval_campaign(campaign_id),
    request_id text NOT NULL CHECK (length(request_id) > 0),
    ordinal bigint GENERATED BY DEFAULT AS IDENTITY,
    phase text NOT NULL,
    case_id text NOT NULL,
    attempt text NOT NULL,
    operation text NOT NULL,
    kind text NOT NULL,
    model_requested text,
    model_returned text,
    java_request_key text,
    provider_request_id text,
    status text NOT NULL DEFAULT 'outcome_unknown',
    http_status integer,
    reserved_nano bigint NOT NULL CHECK (reserved_nano >= 0),
    estimated_nano bigint CHECK (estimated_nano IS NULL OR estimated_nano >= 0),
    input_tokens bigint CHECK (input_tokens IS NULL OR input_tokens >= 0),
    output_tokens bigint CHECK (output_tokens IS NULL OR output_tokens >= 0),
    cached_input_tokens bigint CHECK (cached_input_tokens IS NULL OR cached_input_tokens >= 0),
    cache_write_tokens bigint CHECK (cache_write_tokens IS NULL OR cache_write_tokens >= 0),
    reasoning_tokens bigint CHECK (reasoning_tokens IS NULL OR reasoning_tokens >= 0),
    ttft_seconds double precision,
    elapsed_seconds double precision,
    reserved_at_unix double precision NOT NULL CHECK (reserved_at_unix >= 0),
    PRIMARY KEY (campaign_id, request_id),
    UNIQUE (campaign_id, ordinal)
);

CREATE INDEX eval_request_phase_kind_idx ON agent_storage.eval_request (campaign_id, phase, kind);
