#!/usr/bin/env python3
"""Apply and verify the authoritative PostgreSQL Alembic revision.

The production database predates Alembic ownership.  ``upgrade --adopt-existing``
is the one-time bridge: it only stamps a database that already contains the
known OpenVision core tables, then applies every revision added after the
historical bootstrap baseline.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text


BACKEND_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND_DIR / ".env", override=False)
HISTORICAL_BOOTSTRAP_REVISION = "f4a8c2d19e71"
ADOPTION_TABLES = {"vendors", "faces", "system_users", "classes"}
LOCK_ID = 684203002


class SchemaControlError(RuntimeError):
    pass


def _database_url() -> str:
    value = os.environ.get("DATABASE_URL", "").strip()
    if not value.startswith(("postgresql://", "postgresql+psycopg2://")):
        raise SchemaControlError("DATABASE_URL must reference PostgreSQL")
    return value


def _config() -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", _database_url().replace("%", "%%"))
    return config


def _current_revisions(connection) -> tuple[str, ...]:
    return tuple(MigrationContext.configure(connection).get_current_heads())


def _expected_heads(config: Config) -> tuple[str, ...]:
    return tuple(sorted(ScriptDirectory.from_config(config).get_heads()))


def _adopt_if_required(config: Config, connection) -> bool:
    if _current_revisions(connection):
        return False
    tables = set(inspect(connection).get_table_names())
    if not ADOPTION_TABLES.issubset(tables):
        missing = ", ".join(sorted(ADOPTION_TABLES - tables))
        raise SchemaControlError(
            "Refusing to stamp an unknown or incomplete database; missing core tables: " + missing
        )
    command.stamp(config, HISTORICAL_BOOTSTRAP_REVISION)
    return True


def upgrade(adopt_existing: bool) -> None:
    config = _config()
    engine = create_engine(_database_url(), pool_pre_ping=True)
    try:
        # A dedicated session lock serializes setup reruns and manual deploys.
        with engine.connect() as lock_connection:
            lock_connection.execute(text("SELECT pg_advisory_lock(:lock_id)"), {"lock_id": LOCK_ID})
            try:
                current = _current_revisions(lock_connection)
                if not current:
                    if not adopt_existing:
                        raise SchemaControlError(
                            "Database is not Alembic-managed; rerun with --adopt-existing after legacy bootstrap"
                        )
                    _adopt_if_required(config, lock_connection)
                command.upgrade(config, "head")
            finally:
                lock_connection.execute(
                    text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": LOCK_ID}
                )
    finally:
        engine.dispose()
    verify()


def verify() -> None:
    config = _config()
    expected = _expected_heads(config)
    engine = create_engine(_database_url(), pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            current = tuple(sorted(_current_revisions(connection)))
    finally:
        engine.dispose()
    if current != expected:
        print(
            "Database schema is behind the application; applying pending migrations "
            "under the PostgreSQL deployment lock."
        )
        # Service startup calls `verify`; make that startup path self-healing.
        # upgrade() serializes concurrent starters, safely adopts only a known
        # legacy schema, and calls verify() again after reaching the code head.
        upgrade(adopt_existing=True)
        return
    print(f"Database schema verified at revision {', '.join(expected)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    upgrade_parser = subparsers.add_parser("upgrade")
    upgrade_parser.add_argument("--adopt-existing", action="store_true")
    subparsers.add_parser("verify")
    args = parser.parse_args(argv)
    try:
        if args.command == "upgrade":
            upgrade(args.adopt_existing)
        else:
            verify()
    except SchemaControlError as exc:
        print(f"Schema control failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
