-- grohr-adms-gateway — schema v1 (PostgreSQL 14+). Phase 0 draft; not yet applied anywhere.
-- Every tenant-owned table carries tenant_id and is protected by row-level security.
-- The app connects as role `gateway_app` (NOT owner, NOT superuser) and runs
--   SET app.tenant = '<tenant uuid>'   per request/worker unit of work.
-- Edge ingest resolves serial -> tenant through the SECURITY DEFINER function device_tenant().

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE tenants (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  code          text NOT NULL UNIQUE CHECK (code ~ '^[a-z0-9][a-z0-9-]{1,40}$'),
  name          text NOT NULL,
  status        text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','deleting')),
  default_tz    text NOT NULL DEFAULT 'UTC',
  quotas        jsonb NOT NULL DEFAULT '{"devices":1000,"events_per_sec":200,"queued_commands":100000}',
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sites (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id  uuid NOT NULL REFERENCES tenants(id),
  code       text NOT NULL,
  name       text NOT NULL,
  tz         text,
  UNIQUE (tenant_id, code)
);

CREATE TABLE areas (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id  uuid NOT NULL REFERENCES tenants(id),
  site_id    uuid NOT NULL REFERENCES sites(id),
  parent_id  uuid REFERENCES areas(id),
  code       text NOT NULL,
  name       text NOT NULL,
  UNIQUE (tenant_id, code)
);

CREATE TABLE devices (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL REFERENCES tenants(id),
  area_id          uuid NOT NULL REFERENCES areas(id),
  serial           text NOT NULL CHECK (serial ~ '^[A-Za-z0-9_-]{4,40}$'),
  vendor           text NOT NULL DEFAULT 'zkteco-adms',
  model            text,
  firmware         text,
  tz               text,                       -- null = site/tenant default
  enabled          boolean NOT NULL DEFAULT true,
  comm_key_hash    text,                       -- optional per-device secret where firmware supports it
  state            jsonb NOT NULL DEFAULT '{}',-- last_contact, ip, clock_drift_s, records_used, records_capacity, capacity_estimated
  last_contact_at  timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now()
);
-- One serial belongs to exactly one tenant, globally.
CREATE UNIQUE INDEX devices_serial_uidx ON devices (serial);

CREATE TABLE persons (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES tenants(id),
  external_ref text NOT NULL,                  -- e.g. Frappe Employee name; no HR data held here
  device_pin   text NOT NULL,
  display_name text,                           -- optional, minimised, pushed to devices only if enabled
  active       boolean NOT NULL DEFAULT true,
  UNIQUE (tenant_id, external_ref),
  UNIQUE (tenant_id, device_pin)
);

CREATE TABLE person_area_grants (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES tenants(id),
  person_id   uuid NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
  area_id     uuid NOT NULL REFERENCES areas(id),
  valid_from  timestamptz NOT NULL DEFAULT '-infinity',
  valid_to    timestamptz NOT NULL DEFAULT 'infinity',
  UNIQUE (person_id, area_id, valid_from)
);

CREATE TABLE area_rules (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES tenants(id),
  scope       text NOT NULL CHECK (scope IN ('tenant','site','area','person')),
  scope_id    uuid,                            -- null for scope=tenant
  out_of_area_action text NOT NULL DEFAULT 'accept_and_flag'
              CHECK (out_of_area_action IN ('accept','accept_and_flag','deny_for_attendance')),
  cross_area_inout   text NOT NULL DEFAULT 'allowed'
              CHECK (cross_area_inout IN ('allowed','allowed_if_same_site','flag')),
  max_concurrent_open int,
  transit_minimum_min int,
  area_hours  jsonb,                           -- time-of-day windows
  enabled     boolean NOT NULL DEFAULT true
);

CREATE TABLE sinks (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES tenants(id),
  name        text NOT NULL,
  type        text NOT NULL CHECK (type IN ('grohr-hub','webhook','nats','kafka','s3')),
  config      jsonb NOT NULL DEFAULT '{}',     -- endpoint etc. NO secrets here
  secret_ref  text,                            -- pointer into env/KMS, never the secret
  required    boolean NOT NULL DEFAULT false,  -- purge waits for required sinks
  enabled     boolean NOT NULL DEFAULT true,
  filter      jsonb,
  UNIQUE (tenant_id, name)
);

-- Raw event ledger, partitioned monthly by utc_time. Retention = drop partition.
CREATE TABLE events (
  id               uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  device_id        uuid NOT NULL,
  device_serial    text NOT NULL,
  area_id          uuid NOT NULL,
  device_pin       text NOT NULL,
  person_id        uuid,
  utc_time         timestamptz NOT NULL,
  device_time_raw  text NOT NULL,
  device_tz        text NOT NULL,
  raw_status       text,
  verify_mode      text,
  direction_hint   text CHECK (direction_hint IN ('in','out')),
  verdict          text NOT NULL DEFAULT 'allowed'
                   CHECK (verdict IN ('allowed','not_assigned','unknown_person','disabled','cross_area_flag')),
  verdict_rule     text,
  time_suspect     boolean NOT NULL DEFAULT false,
  received_at      timestamptz NOT NULL DEFAULT now(),
  raw              text,
  -- idempotency: hash of (device_serial, device_pin, device_time_raw). A partitioned table's unique
  -- key must include the partition column; utc_time is derived deterministically from the same inputs.
  event_key        text NOT NULL,
  PRIMARY KEY (id, utc_time),
  UNIQUE (tenant_id, event_key, utc_time)
) PARTITION BY RANGE (utc_time);

CREATE INDEX events_device_time_idx ON events (tenant_id, device_id, utc_time);
CREATE INDEX events_person_time_idx ON events (tenant_id, person_id, utc_time);

-- One row per (event, sink): the transactional outbox. Inserted in the same tx as the event.
CREATE TABLE sink_deliveries (
  event_id     uuid NOT NULL,
  utc_time     timestamptz NOT NULL,
  tenant_id    uuid NOT NULL,
  sink_id      uuid NOT NULL REFERENCES sinks(id),
  status       text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','delivered','dead')),
  attempts     int NOT NULL DEFAULT 0,
  next_try_at  timestamptz NOT NULL DEFAULT now(),
  last_error   text,
  delivered_at timestamptz,
  PRIMARY KEY (event_id, utc_time, sink_id)
);
CREATE INDEX sink_deliveries_work_idx ON sink_deliveries (status, next_try_at) WHERE status = 'pending';

CREATE TABLE commands (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES tenants(id),
  device_id     uuid NOT NULL REFERENCES devices(id),
  type          text NOT NULL,                 -- whitelisted: user_add, user_delete, user_query, info, time_sync, reboot, door_unlock, purge_range, clear_log
  payload       jsonb NOT NULL DEFAULT '{}',
  priority      smallint NOT NULL DEFAULT 5,   -- 1 urgent .. 9 housekeeping
  status        text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','sent','acked','failed','expired','unsupported','cancelled')),
  idem_key      text,
  requested_by  text NOT NULL,
  attempts      int NOT NULL DEFAULT 0,
  result        text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  sent_at       timestamptz,
  done_at       timestamptz,
  expires_at    timestamptz NOT NULL DEFAULT now() + interval '7 days',
  UNIQUE (device_id, idem_key)
);
CREATE INDEX commands_dispatch_idx ON commands (device_id, priority, created_at) WHERE status = 'queued';

CREATE TABLE purge_policies (
  tenant_id        uuid NOT NULL REFERENCES tenants(id),
  scope            text NOT NULL DEFAULT 'tenant' CHECK (scope IN ('tenant','site','device')),
  scope_id         uuid,
  enabled          boolean NOT NULL DEFAULT false,      -- OFF until a dry run is reviewed
  high_watermark   numeric NOT NULL DEFAULT 0.70,
  min_age_days     int NOT NULL DEFAULT 30,
  max_per_day      int NOT NULL DEFAULT 1,
  dry_run          boolean NOT NULL DEFAULT true,
  PRIMARY KEY (tenant_id, scope, scope_id)
);

CREATE TABLE audit_log (                         -- append-only
  id         bigserial PRIMARY KEY,
  tenant_id  uuid,
  at         timestamptz NOT NULL DEFAULT now(),
  actor      text NOT NULL,
  action     text NOT NULL,
  target     text,
  detail     jsonb
);
REVOKE UPDATE, DELETE ON audit_log FROM PUBLIC;

-- Row-level security: every tenant table.
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['sites','areas','devices','persons','person_area_grants','area_rules',
                           'sinks','events','sink_deliveries','commands','purge_policies','audit_log']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                      USING (tenant_id = current_setting('app.tenant', true)::uuid)
                      WITH CHECK (tenant_id = current_setting('app.tenant', true)::uuid)$p$, t);
  END LOOP;
END $$;

-- Edge lookup before a tenant is known: only returns the tenant id and enabled flag.
CREATE FUNCTION device_tenant(p_serial text) RETURNS TABLE (tenant_id uuid, device_id uuid, enabled boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = public AS
$$ SELECT d.tenant_id, d.id, d.enabled AND t.status = 'active'
     FROM devices d JOIN tenants t ON t.id = d.tenant_id WHERE d.serial = p_serial $$;
