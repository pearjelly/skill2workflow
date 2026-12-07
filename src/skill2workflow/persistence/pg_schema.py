"""PostgreSQL identity sequences, queue notifications and native retention triggers."""

from .schema import postgres_ddl


SCHEMA = postgres_ddl() + """
CREATE INDEX IF NOT EXISTS worker_jobs_ownerless_lease ON worker_jobs(lease_until)
    WHERE owner IS NULL AND status IN ('leased','running');
CREATE OR REPLACE FUNCTION notify_job() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status='queued' THEN
        PERFORM pg_notify(TG_TABLE_SCHEMA, 'work');
    ELSIF NEW.status IN ('succeeded','failed','uncertain','cancelled') THEN
        PERFORM pg_notify(TG_TABLE_SCHEMA, NEW.job_id);
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER notify_job_status AFTER INSERT OR UPDATE OF status ON worker_jobs
    FOR EACH ROW EXECUTE FUNCTION notify_job();

CREATE OR REPLACE FUNCTION notify_timer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify(TG_TABLE_SCHEMA, TG_ARGV[0]);
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER notify_recurring_rows AFTER INSERT OR DELETE ON recurring_schedule_summaries
    FOR EACH ROW EXECUTE FUNCTION notify_timer('recurring');
CREATE OR REPLACE TRIGGER notify_recurring_due AFTER UPDATE OF enabled,next_run_at ON recurring_schedule_summaries
    FOR EACH ROW WHEN ((OLD.enabled,OLD.next_run_at) IS DISTINCT FROM (NEW.enabled,NEW.next_run_at))
    EXECUTE FUNCTION notify_timer('recurring');
CREATE OR REPLACE TRIGGER notify_timer_rows AFTER INSERT OR DELETE ON run_timers
    FOR EACH ROW EXECUTE FUNCTION notify_timer('timer');
CREATE OR REPLACE TRIGGER notify_run_due AFTER UPDATE OF due_at ON run_timers
    FOR EACH ROW WHEN (OLD.due_at IS DISTINCT FROM NEW.due_at) EXECUTE FUNCTION notify_timer('timer');

CREATE OR REPLACE FUNCTION notify_clock_lease() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify(TG_TABLE_SCHEMA, 'clock:' || NEW.expires_at::text);
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER notify_clock_lease AFTER UPDATE OF expires_at ON scheduler_leases
    FOR EACH ROW WHEN (NEW.lease_name='recurring-dispatcher' AND NEW.owner_id=OLD.owner_id
                       AND NEW.expires_at>OLD.expires_at) EXECUTE FUNCTION notify_clock_lease();

CREATE OR REPLACE FUNCTION release_workflow_document() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM run_workflow_documents d WHERE d.digest=OLD.digest AND NOT EXISTS (
    SELECT 1 FROM run_checkpoint_workflows c WHERE c.digest=d.digest);
    RETURN OLD;
END $$;
CREATE OR REPLACE TRIGGER release_workflow AFTER DELETE OR UPDATE OF digest ON run_checkpoint_workflows
    FOR EACH ROW EXECUTE FUNCTION release_workflow_document();
CREATE TABLE IF NOT EXISTS workflow_artifacts (
    record_key text primary key references workflow_versions(record_key) on delete cascade,
    document text not null);
INSERT INTO schedule_changes VALUES (1,0) ON CONFLICT DO NOTHING;
CREATE OR REPLACE FUNCTION queue_timeout_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.deadline_us IS NULL AND NOT EXISTS (SELECT 1 FROM audit_events WHERE run_id=NEW.run_id AND event_type='run_failed') THEN
    INSERT INTO pending_timeout_audits VALUES (NEW.run_id) ON CONFLICT DO NOTHING;
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER queue_timeout AFTER INSERT OR UPDATE ON run_deadline_index
    FOR EACH ROW EXECUTE FUNCTION queue_timeout_audit();
CREATE OR REPLACE FUNCTION acknowledge_timeout_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.event_type='run_failed' THEN DELETE FROM pending_timeout_audits WHERE run_id=NEW.run_id; END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER acknowledge_timeout AFTER INSERT ON audit_events
    FOR EACH ROW EXECUTE FUNCTION acknowledge_timeout_audit();

ALTER TABLE runs ADD COLUMN IF NOT EXISTS retention_sequence bigint GENERATED ALWAYS AS IDENTITY;
ALTER TABLE schedule_dispatches ADD COLUMN IF NOT EXISTS retention_sequence bigint GENERATED ALWAYS AS IDENTITY;
CREATE INDEX IF NOT EXISTS runs_retention_sequence ON runs(retention_sequence);
CREATE INDEX IF NOT EXISTS dispatch_retention_sequence ON schedule_dispatches(retention_sequence);

CREATE OR REPLACE FUNCTION retention_timestamp(raw text) RETURNS timestamptz LANGUAGE plpgsql STABLE AS $$
BEGIN
    RETURN raw::timestamptz;
EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN RETURN NULL;
END $$;
"""
