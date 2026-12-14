"""Workspace maintenance: create / edit by id / delete by id (local owner)."""
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models import Question, User, Workspace, WorkspaceMember


@pytest.mark.asyncio
async def test_local_owner_can_create_edit_and_delete_workspaces(db_session, test_workspace, monkeypatch):
    db = db_session
    _fixture_ws = test_workspace
    owner_token = "owner-" + uuid4().hex
    cfg = get_settings()
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(cfg, "api_token", owner_token)
    await enroll_token(db, owner_token)
    factory = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)

    async def request_db():
        async with factory() as conn:
            yield conn

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)

    headers = {"X-Api-Token": owner_token}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            # 未认证 401
            assert (await client.get("/settings/workspaces")).status_code == 401

            # 单工作空间模式: 禁止新建额外工作空间 (409 SINGLE_WORKSPACE_ONLY)
            created = await client.post(
                "/settings/workspaces",
                headers=headers,
                json={"name": "  新空间  ", "target_role": "AI Agent 工程师", "target_level": "P6"},
            )
            assert created.status_code == 409, created.text
            assert created.json()["detail"]["code"] == "SINGLE_WORKSPACE_ONLY"

            # 确保主空间 personal 存在 (幂等初始化仍可用)
            p_res = await client.post("/settings/workspaces/personal", headers=headers)
            assert p_res.status_code == 200, p_res.text
            ws = p_res.json()["workspace"]
            assert ws["slug"] == "personal"
            assert ws["is_demo"] is False

            # 列表最多返回 1 个唯一主空间，配额 max_workspaces == 1
            list_res = await client.get("/settings/workspaces", headers=headers)
            assert list_res.status_code == 200
            list_body = list_res.json()
            assert list_body["quota"]["max_workspaces"] == 1
            assert [item["slug"] for item in list_body["workspaces"]] == ["personal"]

            # 编辑主空间资料仍允许
            updated = await client.patch(
                f"/settings/workspaces/{ws['id']}",
                headers=headers,
                json={"name": "改名后", "target_role": "SRE", "target_level": "P7"},
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["workspace"]["name"] == "改名后"
            assert updated.json()["workspace"]["target_role"] == "SRE"
            fresh = (
                await db.execute(
                    select(Workspace)
                    .where(Workspace.id == ws["id"])
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            assert fresh.name == "改名后" and fresh.target_role == "SRE" and fresh.target_level == "P7"

            # 空编辑 422 / 不存在 id 404
            assert (await client.patch(f"/settings/workspaces/{ws['id']}", headers=headers, json={})).status_code == 422
            assert (await client.patch("/settings/workspaces/999999", headers=headers, json={"name": "x"})).status_code == 404

            # 删除唯一空间被单工作空间策略拦截 (409 SINGLE_WORKSPACE_ONLY)
            deleted = await client.request(
                "DELETE", f"/settings/workspaces/{ws['id']}", headers=headers, json={"confirm_slug": ws["slug"]}
            )
            assert deleted.status_code == 409, deleted.text
            assert deleted.json()["detail"]["code"] == "SINGLE_WORKSPACE_ONLY"
            assert (await db.get(Workspace, ws["id"])) is not None
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_scoped_tenant_cannot_create_or_manage_other_workspaces(db_session, test_workspace, monkeypatch):
    db = db_session
    _fixture_ws = test_workspace
    other = Workspace(slug="tenant-" + uuid4().hex, name="tenant space", is_demo=False)
    db.add(other)
    await db.commit()
    a_token, owner_token = "a-" + uuid4().hex, "owner-" + uuid4().hex
    cfg = get_settings()
    await enroll_token(db, a_token, other.slug)
    monkeypatch.setattr(cfg, "api_token", owner_token)
    await enroll_token(db, owner_token)
    factory = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)

    async def request_db():
        async with factory() as conn:
            yield conn

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            # 租户 token: 列表只见自己空间
            scoped = {"X-Api-Token": a_token}
            listing = (await client.get("/settings/workspaces", headers=scoped)).json()["workspaces"]
            assert [w["slug"] for w in listing] == [other.slug]

            # 租户不能创建空间(local owner required)
            assert (await client.post("/settings/workspaces", headers=scoped, json={"name": "x"})).status_code == 403

            # 租户不能编辑/删除其他空间(local owner required 403)
            assert (await client.patch(f"/settings/workspaces/{other.id}", headers=scoped, json={"name": "hack"})).status_code == 403
            assert (await client.request(
                "DELETE", f"/settings/workspaces/{other.id}", headers=scoped, json={"confirm_slug": other.slug}
            )).status_code == 403

            # 本地 owner 也不能操作租户空间(404)
            owner = {"X-Api-Token": owner_token}
            assert (await client.patch(f"/settings/workspaces/{other.id}", headers=owner, json={"name": "hack"})).status_code == 404
            assert (await client.request(
                "DELETE", f"/settings/workspaces/{other.id}", headers=owner, json={"confirm_slug": other.slug}
            )).status_code == 404
    finally:
        app.dependency_overrides.clear()
