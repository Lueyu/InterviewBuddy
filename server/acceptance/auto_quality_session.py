"""Offline row bindings for the frozen Auto suites. No DB writes or provider calls."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

WORKSPACE_ID = 42
PROJECT_ID = 17


class FixtureSession:
    """Supply ORM-shaped rows while production builds and consumes its own queries."""

    def __init__(self, project=None, analysis=None, jd=None, reply=None, messages=(), role=""):
        self.rows = {
            "Project": project, "ProjectAnalysis": analysis, "JdSource": jd,
        }
        self.messages = {m.id: m for m in (*messages, reply) if m is not None}
        self.role = role
        self.dirty = set()
        self.info = {}

    @asynccontextmanager
    async def session(self):
        # Parallel context branches see the same immutable fixture, never a database.
        yield self

    async def execute(self, statement):
        from sqlalchemy.engine.result import IteratorResult, SimpleResultMetaData

        # There are no account overlays, exam scores or skill history in either suite.
        return IteratorResult(SimpleResultMetaData(["value"]), iter(()))

    async def scalars(self, statement):
        column = statement.column_descriptions[0]
        row = self.rows.get(column["entity"].__name__)
        value = getattr(row, column["name"], row)
        return SimpleNamespace(all=lambda: [] if value is None else [value], first=lambda: value)

    async def commit(self):
        # Telemetry and session metadata are intentionally not persisted.
        pass

    async def scalar(self, statement):
        if statement.is_insert:
            return None  # An offline turn has no persisted routing decision ID.
        model = statement.column_descriptions[0]["entity"].__name__
        if model in ("Exam", "DecisionRecord", "AuthoredDocument"):
            return None
        if model == "DeviceTask":
            return 0
        if model == "Workspace":
            return WORKSPACE_ID if statement.column_descriptions[0]["name"] == "id" else False
        name = statement.column_descriptions[0]["name"]
        if name != "StudyMessage":
            return self.rows[name]
        ids = [value for key, value in statement.compile().params.items() if key.startswith("id_")]
        if not ids:
            raise ValueError("Unexpected study message query")
        return self.messages.get(ids[0])

    async def get(self, entity, identifier):
        if entity.__name__ == "Workspace" and identifier == WORKSPACE_ID:
            from app.models.workspace import Workspace
            return Workspace(id=WORKSPACE_ID, slug="offline", name="offline")
        if entity.__name__ == "Project" and identifier == PROJECT_ID:
            return self.rows["Project"]
        if entity.__name__ != "StudySession" or identifier != 1:
            raise ValueError("Unexpected study session lookup")
        project = self.rows["Project"]
        return SimpleNamespace(
            id=1, workspace_id=WORKSPACE_ID, created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            context={"topic": "Interview coaching", "target_role": self.role,
                     "skill_ids": [], "project_id": project.id if project else None, "mode": "auto"},
        )
