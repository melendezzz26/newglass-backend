"""Estado público del esquema frente a la cabeza de Alembic."""
from types import SimpleNamespace

from app.shared.observability.health import schema_status


class FakeConnection:
    def __init__(self, revisions):
        self.revisions = revisions

    def execute(self, statement):
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: self.revisions)
        )


def test_previous_migration_revision_reports_pending():
    # Simula una base con una revisión anterior a la cabeza actual.
    connection = FakeConnection(["older_revision"])
    assert schema_status(connection, expected_heads={"current_head"}) == "pendiente"


def test_current_migration_head_reports_ok():
    connection = FakeConnection(["current_head"])
    assert schema_status(connection, expected_heads={"current_head"}) == "ok"


def test_missing_alembic_version_reports_pending():
    class MissingVersionTable:
        def execute(self, statement):
            raise RuntimeError("table missing")

    assert schema_status(MissingVersionTable(), expected_heads={"current_head"}) == "pendiente"
