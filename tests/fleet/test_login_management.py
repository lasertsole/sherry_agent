"""Default admin seeding, remember-me, and admin user management endpoints."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, cast

import pytest
from aiohttp.test_utils import TestClient, TestServer

from fleet.bootstrap import (
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_ADMIN_TENANT,
    DEFAULT_ADMIN_USERNAME,
    bootstrap_default_admin,
)
from fleet.config import IngressConfig
from fleet.ingress import create_app
from fleet.security import REMEMBER_REFRESH_TTL_S, refresh_cookie
from fleet.store import FleetStore

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]


class _FakeManager:
    def __init__(self) -> None:
        self.created: list[str] = []
        self.removed: list[str] = []

    async def create(self, tenant: str, **_kwargs: Any) -> dict[str, Any]:
        self.created.append(tenant)
        return {"tenant_id": tenant}

    async def remove(self, tenant: str) -> None:
        self.removed.append(tenant)

    async def supervise_forever(self) -> None:
        import asyncio

        await asyncio.Event().wait()


def _config(tmp_path: Path) -> IngressConfig:
    return IngressConfig(
        host="127.0.0.1",
        port=0,
        db_path=tmp_path / "fleet.db",
        jwt_secret="test-secret-0123456789-0123456789-abc",
        static_dir=None,
    )


@pytest.mark.asyncio
async def test_bootstrap_default_admin_is_idempotent(tmp_path: Path):
    store = FleetStore(tmp_path / "fleet.db")
    await store.init()
    manager = _FakeManager()

    assert await bootstrap_default_admin(store, cast(Any, manager)) is True
    assert await bootstrap_default_admin(store, cast(Any, manager)) is False
    assert manager.created == [DEFAULT_ADMIN_TENANT]
    assert await store.count_users() == 1
    assert await store.count_admins() == 1
    admin = await store.get_user_by_username(DEFAULT_ADMIN_USERNAME)
    assert admin is not None and admin["must_change_password"] == 1
    assert store.verify_password(DEFAULT_ADMIN_PASSWORD, admin["password_hash"])


@pytest.mark.asyncio
async def test_init_migrates_legacy_users_table(tmp_path: Path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, "
            "password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user', "
            "tenant_id TEXT NOT NULL, created_at INTEGER NOT NULL)"
        )
    store = FleetStore(path)
    await store.init()
    user = await store.create_user("alice", "password123", tenant_id="alice")
    assert user["must_change_password"] is False


@pytest.mark.asyncio
async def test_remember_me_and_first_login_password_change(tmp_path: Path):
    config = _config(tmp_path)
    store = FleetStore(config.db_path)
    await store.init()
    await store.create_user(
        "admin", "initial-pass-123", tenant_id="admin", role="admin", must_change_password=True
    )
    manager = _FakeManager()
    app = await create_app(config, store, cast(Any, manager))
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        res = await client.post(
            "/auth/login",
            json={"username": "admin", "password": "initial-pass-123", "remember": True},
        )
        assert res.status == 200
        body = await res.json()
        assert body["user"]["must_change_password"] is True
        assert body["remember"] is True
        assert int(res.cookies[refresh_cookie(config)]["max-age"]) == REMEMBER_REFRESH_TTL_S

        status = await (await client.get("/auth/status")).json()
        assert status["remember"] is True
        assert status["user"]["must_change_password"] is True

        changed = await client.put(
            "/auth/account",
            json={"password": "initial-pass-123", "new_password": "personal-pass-456"},
        )
        assert changed.status == 200
        assert (await changed.json())["user"]["must_change_password"] is False
        assert int(changed.cookies[refresh_cookie(config)]["max-age"]) == REMEMBER_REFRESH_TTL_S

        # Cancel auto-login: refresh cookie cleared, access cookie still works.
        revoked = await client.post("/auth/remember/revoke")
        assert revoked.status == 200
        assert revoked.cookies[refresh_cookie(config)]["max-age"] == "0"
        assert revoked.cookies[refresh_cookie(config)].value == ""
        # The current access cookie still authenticates (no forced logout).
        assert (await client.get("/auth/me")).status == 200
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_admin_user_crud_and_role_gate(tmp_path: Path):
    config = _config(tmp_path)
    store = FleetStore(config.db_path)
    await store.init()
    admin = await store.create_user("boss", "password123", tenant_id="boss", role="admin")
    alice = await store.create_user("alice", "password123", tenant_id="alice")
    manager = _FakeManager()
    app = await create_app(config, store, cast(Any, manager))
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        assert (
            await client.post("/auth/login", json={"username": "alice", "password": "password123"})
        ).status == 200
        assert (await client.get("/auth/admin/users")).status == 403
        assert (await client.post("/auth/remember/revoke")).status == 403
        assert (await client.post("/auth/logout")).status == 200

        assert (
            await client.post("/auth/login", json={"username": "boss", "password": "password123"})
        ).status == 200
        listed = await (await client.get("/auth/admin/users")).json()
        assert [u["username"] for u in listed["users"]] == ["boss", "alice"]

        created = await client.post(
            "/auth/admin/users",
            json={"username": "bob", "password": "password456", "role": "user"},
        )
        assert created.status == 201
        assert (await created.json())["user"]["tenant_id"] == "bob"
        assert manager.created == ["bob"]

        assert (
            await client.post(
                "/auth/admin/users", json={"username": "bad!", "password": "password456"}
            )
        ).status == 400
        assert (await client.delete(f"/auth/admin/users/{admin['id']}")).status == 403
        assert (await client.delete("/auth/admin/users/9999")).status == 404

        deleted = await client.delete(f"/auth/admin/users/{alice['id']}")
        assert deleted.status == 200
        assert manager.removed == ["alice"]
        assert await store.get_user_by_id(alice["id"]) is None
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_delete_user_cascades_tenants_and_refresh_tokens(tmp_path: Path):
    store = FleetStore(tmp_path / "fleet.db")
    await store.init()
    alice = await store.create_user("alice", "password123", tenant_id="alice")
    await store.add_user_tenant(alice["id"], "team-a")
    await store.save_refresh("jti-alice", alice["id"], 2**31 - 1)
    assert await store.refresh_active("jti-alice", alice["id"]) is True
    assert len(await store.list_user_tenants(alice["id"])) >= 2

    assert await store.delete_user(alice["id"]) is True
    assert await store.get_user_by_id(alice["id"]) is None
    assert await store.list_user_tenants(alice["id"]) == []
    assert await store.refresh_active("jti-alice", alice["id"]) is False


@pytest.mark.asyncio
async def test_admin_routes_enforce_limit_and_last_admin(tmp_path: Path):
    config = _config(tmp_path)
    store = FleetStore(config.db_path)
    await store.init()
    admin = await store.create_user("boss", "password123", tenant_id="boss", role="admin")
    second = await store.create_user("vice", "password123", tenant_id="vice", role="admin")
    manager = _FakeManager()
    app = await create_app(config, store, cast(Any, manager))
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        assert (
            await client.post("/auth/login", json={"username": "boss", "password": "password123"})
        ).status == 200
        # Cannot delete self, and cannot delete the last remaining admin.
        assert (await client.delete(f"/auth/admin/users/{admin['id']}")).status == 403
        assert (await client.delete(f"/auth/admin/users/{second['id']}")).status == 200
        assert await store.count_admins() == 1

        # Fill to the 30-account cap, then the next creation is refused.
        for i in range(29):
            created = await client.post(
                "/auth/admin/users",
                json={"username": f"user{i:02d}", "password": "password123"},
            )
            assert created.status == 201
        assert await store.count_users() == 30
        refused = await client.post(
            "/auth/admin/users",
            json={"username": "overflow", "password": "password123"},
        )
        assert refused.status == 403
        assert (await refused.json())["error"] == "user_limit"

        # list_users exposes cell/membership metadata for the admin tab.
        listed = await (await client.get("/auth/admin/users")).json()
        assert len(listed["users"]) == 30
        assert all("tenants" in u and "created_at" in u for u in listed["users"])
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_login_without_remember_uses_short_refresh_cookie(tmp_path: Path):
    config = _config(tmp_path)
    store = FleetStore(config.db_path)
    await store.init()
    await store.create_user("alice", "password123", tenant_id="alice")
    manager = _FakeManager()
    app = await create_app(config, store, cast(Any, manager))
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        res = await client.post(
            "/auth/login", json={"username": "alice", "password": "password123"}
        )
        assert res.status == 200
        assert (await res.json())["remember"] is False
        assert int(res.cookies[refresh_cookie(config)]["max-age"]) == config.refresh_ttl_s
        assert config.refresh_ttl_s < REMEMBER_REFRESH_TTL_S
    finally:
        await client.close()
