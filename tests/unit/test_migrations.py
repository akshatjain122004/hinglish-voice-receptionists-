"""`app/migrations.py` adds columns to an *existing* table without touching
its data. SQLModel's `create_all` only creates missing tables — it never
alters a table that's already there — and `data/app.db` already holds real
Phase 4 appointments, so this can't just be "recreate the schema"."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app import migrations

OLD_SCHEMA_SQL = """
CREATE TABLE appointment (
    id INTEGER PRIMARY KEY,
    patient_name VARCHAR NOT NULL,
    phone VARCHAR NOT NULL,
    service VARCHAR NOT NULL,
    "start" DATETIME NOT NULL,
    "end" DATETIME NOT NULL,
    status VARCHAR NOT NULL,
    created_at DATETIME NOT NULL
)
"""

# notificationoutbox as it existed right after 6.0b, before 6.6 added
# whatsapp_message_id/delivery_status for the delivery-status webhook.
OLD_OUTBOX_SCHEMA_SQL = """
CREATE TABLE notificationoutbox (
    id INTEGER PRIMARY KEY,
    kind VARCHAR NOT NULL,
    appointment_id INTEGER NOT NULL,
    payload_json VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    attempts INTEGER NOT NULL,
    last_error VARCHAR,
    created_at DATETIME NOT NULL,
    sent_at DATETIME
)
"""


def _old_schema_engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with Session(engine) as session:
        session.exec(text(OLD_SCHEMA_SQL))
        session.exec(
            text(
                """
                INSERT INTO appointment
                    (patient_name, phone, service, "start", "end", status, created_at)
                VALUES
                    ('Ravi', '+919829012345', 'cleaning',
                     '2026-11-10 17:30:00', '2026-11-10 18:00:00',
                     'confirmed', '2026-11-09 09:00:00')
                """
            )
        )
        session.commit()
    return engine


def _old_outbox_schema_engine():
    """Simulates the real situation found in `data/app.db` on 2026-11-14:
    `appointment` already has `reminder_sent_at` (migrated once already),
    but `notificationoutbox` — created fresh by `db.create_all()` right
    after 6.0b, before 6.6 added two more columns to the model — doesn't
    have `whatsapp_message_id`/`delivery_status` yet."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with Session(engine) as session:
        session.exec(text(OLD_SCHEMA_SQL))
        session.exec(text('ALTER TABLE appointment ADD COLUMN "reminder_sent_at" DATETIME'))
        session.exec(text(OLD_OUTBOX_SCHEMA_SQL))
        session.exec(
            text(
                """
                INSERT INTO notificationoutbox
                    (kind, appointment_id, payload_json, status, attempts, created_at)
                VALUES
                    ('confirmation', 1, '{}', 'sent', 1, '2026-11-14 09:00:00')
                """
            )
        )
        session.commit()
    return engine


def _columns(engine, table: str) -> set[str]:
    with Session(engine) as session:
        rows = session.exec(text(f"PRAGMA table_info({table})")).all()
    return {row[1] for row in rows}


def test_adds_missing_column_to_old_schema():
    engine = _old_schema_engine()
    assert "reminder_sent_at" not in _columns(engine, "appointment")

    migrations.run_migrations(engine)

    assert "reminder_sent_at" in _columns(engine, "appointment")


def test_keeps_existing_rows_intact():
    engine = _old_schema_engine()
    migrations.run_migrations(engine)

    with Session(engine) as session:
        row = session.exec(text("SELECT * FROM appointment")).mappings().first()

    assert row["patient_name"] == "Ravi"
    assert row["phone"] == "+919829012345"
    assert row["status"] == "confirmed"
    assert row["start"] == "2026-11-10 17:30:00"
    assert row["reminder_sent_at"] is None


def test_safe_to_run_twice():
    engine = _old_schema_engine()
    migrations.run_migrations(engine)
    migrations.run_migrations(engine)  # must not raise ("duplicate column")

    assert "reminder_sent_at" in _columns(engine, "appointment")


def test_adds_delivery_tracking_columns_to_old_outbox_schema():
    """6.6: the delivery-status webhook needs `whatsapp_message_id` (to look
    a row up by Meta's message id) and `delivery_status` (sent/delivered/
    read/failed, distinct from NotificationOutbox.status which only tracks
    whether *our* send attempt succeeded)."""
    engine = _old_outbox_schema_engine()
    assert "whatsapp_message_id" not in _columns(engine, "notificationoutbox")
    assert "delivery_status" not in _columns(engine, "notificationoutbox")

    migrations.run_migrations(engine)

    assert "whatsapp_message_id" in _columns(engine, "notificationoutbox")
    assert "delivery_status" in _columns(engine, "notificationoutbox")
    with Session(engine) as session:
        row = session.exec(text("SELECT * FROM notificationoutbox")).mappings().first()
    assert row["kind"] == "confirmation"
    assert row["status"] == "sent"
    assert row["whatsapp_message_id"] is None


def test_noop_on_already_current_schema():
    """A brand-new DB created via db.create_all() already has every column —
    running migrations against it must be a no-op, not an error."""
    from app import db as db_module

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    db_module.create_all(engine)

    migrations.run_migrations(engine)  # must not raise

    assert "reminder_sent_at" in _columns(engine, "appointment")
