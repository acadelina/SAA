-- Shifting Hulls storage schema.
-- Safe to run more than once: every object uses IF NOT EXISTS.

-- Every delivered Redis entry is kept here, keyed on the stream and the Redis
-- entry id. The payload hash is a SHA-256 of the full raw payload, before any
-- truncation, so distinct deliveries never collapse into one audit row.
CREATE TABLE IF NOT EXISTS raw_messages (
    stream TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload JSONB NOT NULL,
    PRIMARY KEY (stream, entry_id)
);

CREATE TABLE IF NOT EXISTS clean_ais (
    message_id TEXT PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL,
    mmsi TEXT NOT NULL,
    imo TEXT,
    name TEXT NOT NULL,
    flag TEXT NOT NULL,
    call_sign TEXT NOT NULL,
    lat DOUBLE PRECISION NOT NULL,
    lon DOUBLE PRECISION NOT NULL,
    sog DOUBLE PRECISION NOT NULL,
    cog DOUBLE PRECISION NOT NULL,
    heading INTEGER NOT NULL,
    nav_status INTEGER NOT NULL,
    draft DOUBLE PRECISION,
    ship_type INTEGER NOT NULL,
    inserted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS clean_compliance (
    message_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    imo TEXT,
    name TEXT,
    mmsi TEXT,
    event_time TIMESTAMPTZ NOT NULL,
    publish_time TIMESTAMPTZ NOT NULL,
    note TEXT,
    inserted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS clean_results (
    message_id TEXT PRIMARY KEY,
    day INTEGER NOT NULL,
    plan_id TEXT NOT NULL,
    imo TEXT NOT NULL,
    mmsi TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reported_at TIMESTAMPTZ NOT NULL,
    inserted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (day, plan_id, imo, mmsi)
);

-- message_id includes the rejection reason, so one payload can be quarantined
-- under different rules without the first row hiding the second.
-- payload is text, not jsonb: quarantine must keep values such as NaN that
-- standard JSON and jsonb refuse, and nothing may be silently dropped.
CREATE TABLE IF NOT EXISTS quarantine (
    stream TEXT NOT NULL,
    message_id TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    reason TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (stream, message_id)
);

-- One row per daily decision. method identifies which ranker produced it:
-- 'churn_rule' (the crude Week 2 baseline), 'random', 'scorer' (the risk
-- scorer) or 'stub_agent' (the stub agent, through the MCP tools).
CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT PRIMARY KEY,
    day INTEGER NOT NULL,
    method TEXT NOT NULL,
    budget INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Every plan passes the plan validator (shifting_hulls.plan_validator).
-- status is 'accepted' for a valid plan that was executed, 'rejected' for an
-- invalid plan that was not, and 'fallback' for the scorer's top-K executed
-- in its place (docs/specs/simulation_rules.md 1.3), or 'short' for a fallback
-- that could not be filled to K and was not executed. detail holds a rejected
-- plan's items and the validator's reasons, or the plan id a fallback
-- replaces. An agent method's plan, accepted or rejected, also records the
-- agent's error ('agent_error'), if any, and for the LLM agent the model and
-- prompt versions that made it. Added with ALTER so an existing database
-- picks them up too.
ALTER TABLE plans ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'accepted';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS detail JSONB;
-- Dropped and re-added so a rerun of this file, or a later change to the
-- list, leaves exactly one constraint.
ALTER TABLE plans DROP CONSTRAINT IF EXISTS plans_status_check;
ALTER TABLE plans ADD CONSTRAINT plans_status_check
    CHECK (status IN ('accepted', 'rejected', 'fallback', 'short'));

CREATE TABLE IF NOT EXISTS plan_items (
    plan_id TEXT NOT NULL REFERENCES plans (plan_id),
    rank INTEGER NOT NULL,
    imo TEXT NOT NULL,
    score DOUBLE PRECISION,
    reason TEXT,
    PRIMARY KEY (plan_id, imo)
);

-- Every tool call an agent method made on a day, in order, as the MCP tool
-- server received it (shifting_hulls.mcp_server): the arguments as sent, the
-- tool's JSON output (null on an error), whether it succeeded, the error if
-- not, and the server-side latency. plan_id is the plan executed that day (or
-- the short fallback). Written only with a freshly inserted plan, so a rerun
-- of a stored day adds nothing.
CREATE TABLE IF NOT EXISTS agent_tool_calls (
    day INTEGER NOT NULL,
    method TEXT NOT NULL,
    seq INTEGER NOT NULL,
    plan_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    arguments JSONB NOT NULL,
    ok BOOLEAN NOT NULL,
    error TEXT,
    latency_ms DOUBLE PRECISION NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (day, method, seq)
);
-- Added with ALTER so a database created before the column picks it up too.
ALTER TABLE agent_tool_calls ADD COLUMN IF NOT EXISTS result JSONB;

-- The registry of scorer versions (shifting_hulls.model_store): where each
-- version's file is, what it was trained on, and which one is current. The
-- daily scripts load the current version when --model is not given.
CREATE TABLE IF NOT EXISTS models (
    version TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    info JSONB NOT NULL,
    is_current BOOLEAN NOT NULL DEFAULT false,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS models_one_current_idx ON models (is_current) WHERE is_current;

CREATE INDEX IF NOT EXISTS raw_messages_received_at_idx ON raw_messages (received_at);
CREATE INDEX IF NOT EXISTS clean_ais_mmsi_ts_idx ON clean_ais (mmsi, ts);
CREATE INDEX IF NOT EXISTS clean_ais_imo_idx ON clean_ais (imo);
CREATE INDEX IF NOT EXISTS clean_compliance_imo_idx ON clean_compliance (imo);
CREATE INDEX IF NOT EXISTS clean_compliance_publish_time_idx ON clean_compliance (publish_time);
CREATE INDEX IF NOT EXISTS clean_results_day_idx ON clean_results (day);
CREATE INDEX IF NOT EXISTS plans_day_idx ON plans (day);
CREATE INDEX IF NOT EXISTS plan_items_plan_id_idx ON plan_items (plan_id);
