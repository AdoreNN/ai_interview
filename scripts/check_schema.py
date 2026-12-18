import os
import sys

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Inspector


def check_keys(inspector: Inspector) -> None:
    if "ck_sessions_failed_v2_only" not in {
        item["name"] for item in inspector.get_check_constraints("sessions")
    }:
        raise SystemExit("Product version check for failed sessions is missing")
    for table, columns in (
        ("attempt_balances", ["user_id"]),
        ("attempt_reservations", ["session_id"]),
        ("interview_mutations", ["user_id", "operation", "idempotency_key"]),
        ("session_revisions", ["session_id", "revision"]),
        ("session_creations", ["user_id", "idempotency_key"]),
    ):
        if inspector.get_pk_constraint(table)["constrained_columns"] != columns:
            raise SystemExit(f"{table} primary key is invalid")
    if ["session_id", "job_type", "dedupe_key"] not in [
        item["column_names"] for item in inspector.get_unique_constraints("jobs")
    ]:
        raise SystemExit("jobs deduplication constraint is missing")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"present", "absent"}:
        raise SystemExit("usage: check_schema.py present|absent")

    engine = create_engine(os.environ["DATABASE_URL"])
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    domain_tables = {
        "users", "sessions", "refresh_sessions", "session_revisions", "session_creations", "jobs",
        "attempt_balances", "attempt_reservations", "interview_mutations",
    }

    if sys.argv[1] == "present":
        if not domain_tables.issubset(tables):
            raise SystemExit(f"missing domain tables: {sorted(domain_tables - tables)}")
        if set(inspector.get_foreign_keys("sessions")[0]["referred_columns"]) != {"id"}:
            raise SystemExit("sessions.user_id foreign key is invalid")
        indexes = {item["name"] for item in inspector.get_indexes("sessions")}
        if "ix_sessions_user_id" not in indexes:
            raise SystemExit("sessions.user_id index is missing")
        check_keys(inspector)
        columns = {item["name"] for item in inspector.get_columns("sessions")}
        required_columns = {"resume_context", "interview_state", "api_version", "mode", "answer_limit_seconds"}
        if not required_columns.issubset(columns):
            raise SystemExit(
                f"missing integrated session columns: {sorted(required_columns - columns)}"
            )
    elif domain_tables & tables:
        raise SystemExit(f"domain tables still present: {sorted(domain_tables & tables)}")


if __name__ == "__main__":
    main()
