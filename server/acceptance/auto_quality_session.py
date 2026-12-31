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

    def _live_reply(self, params, now):
        reply = self.messages.get(params["id_1"])
        if (reply is not None and reply.status == params["status_1"]
                and reply.attempt == params["attempt_1"] and reply.expires_at is not None and reply.expires_at > now):
            return reply
        return None

    async def execute(self, statement):
        from sqlalchemy.engine.result import IteratorResult, SimpleResultMetaData

        names = [c["name"] for c in statement.column_descriptions] if statement.is_select else []
        if names == ["StudyMessage", "clock_timestamp"]:
            now = datetime.now(timezone.utc)
            reply = self._live_reply(statement.compile().params, now)
            rows = [(reply, now)] if reply is not None else []
            return IteratorResult(SimpleResultMetaData(names), iter(rows))

        # There are no account overlays, exam scores or skill history in either suite.
        return IteratorResult(SimpleResultMetaData(["value"]), iter(()))

    async def scalars(self, statement):
        column = statement.column_descriptions[0]
        if column["name"] == "StudyMessage":
            # Bind the completed rows only. Production follows the selected parent chain.
            params = statement.compile().params
            messages = [
                msg for msg in self.messages.values()
                if msg.id < params["id_1"] and msg.session_id == params["session_id_1"]
                and msg.project_id == params.get("project_id_1") and msg.status == params["status_1"]
            ]
            messages.sort(key=lambda msg: msg.id, reverse=True)
            return SimpleNamespace(all=lambda: messages, first=lambda: messages[0] if messages else None)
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
        if model in ("Exam", "DecisionRecord", "AuthoredDocument", "CareerAsset"):
            return None
        if model == "DeviceTask":
            return 0
        if model == "Workspace":
            return WORKSPACE_ID if statement.column_descriptions[0]["name"] == "id" else False
        name = statement.column_descriptions[0]["name"]
        if name != "StudyMessage":
            return self.rows[name]
        params = statement.compile().params
        if "attempt_1" in params:
            return self._live_reply(params, datetime.now(timezone.utc))
        ids = [value for key, value in params.items() if key.startswith("id_")]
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
