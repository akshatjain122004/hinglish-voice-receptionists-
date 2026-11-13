"""Idempotent "add column if missing" migrations.

SQLModel's `create_all` creates missing *tables* but never alters a table
that already exists, and `data/app.db` already holds real appointments from
Phase 4 — so a new column on `Appointment` needs an explicit, data-safe
migration, not a schema recreate. Chosen over Alembic at this size (one
table, one column so far): see docs/architecture.md.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlmodel import Session

from app import db as db_module

# (table, column, SQLite column type) for every column added after a table's
# original `create_all`. Append here, never rewrite a past entry.
_ADDED_COLUMNS: list[tuple[str, str, str]] = [
    ("appointment", "reminder_sent_at", "DATETIME"),
    ("notificationoutbox", "whatsapp_message_id", "VARCHAR"),
    ("notificationoutbox", "delivery_status", "VARCHAR"),
    ("appointment", "gcal_event_id", "VARCHAR"),
    # DEFAULT, not just NOT NULL: every pre-Phase-7 row is a WhatsApp send
    # that predates this column, and must read back as "whatsapp", not NULL,
    # or send_pending's channel filter would silently never pick it up again.
    ("notificationoutbox", "channel", "VARCHAR NOT NULL DEFAULT 'whatsapp'"),
]


def _table_exists(session: Session, table: str) -> bool:
    row = session.exec(
        text(f"SELECT 1 FROM sqlite_master WHERE type='table' AND name='{table}'")
    ).first()
    return row is not None


def _existing_columns(session: Session, table: str) -> set[str]:
    rows = session.exec(text(f"PRAGMA table_info({table})")).all()
    return {row[1] for row in rows}


def run_migrations(engine: Engine | None = None) -> None:
    """Add every missing column in `_ADDED_COLUMNS`. Safe to call on every
    startup and more than once per process — already-present columns are
    skipped. A table that doesn't exist yet is skipped too rather than
    erroring: `db.create_all()` (always called before this, in practice)
    would have created it with every current column already, so this only
    happens for a DB snapshot — like some of this file's own tests — that
    predates the table entirely."""
    engine = engine or db_module.engine
    with Session(engine) as session:
        for table, column, column_type in _ADDED_COLUMNS:
            if not _table_exists(session, table):
                continue
            if column not in _existing_columns(session, table):
                session.exec(text(f'ALTER TABLE {table} ADD COLUMN "{column}" {column_type}'))
        session.commit()
