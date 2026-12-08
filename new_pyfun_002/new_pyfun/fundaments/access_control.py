"""Database-backed permissions; never trust a user_id from request parameters."""
from __future__ import annotations

from .postgresql import Database
from .user_handler import Principal


class AccessControl:
    def __init__(self, db: Database):
        self._db = db

    async def has_permission(self, actor: Principal, permission: str) -> bool:
        if not actor.active or not permission:
            return False
        row = await self._db.fetchrow(
            "SELECT EXISTS (SELECT 1 FROM hub_user_roles ur "
            "JOIN hub_role_permissions rp ON rp.role_id=ur.role_id "
            "JOIN hub_permissions p ON p.id=rp.permission_id "
            "WHERE ur.user_id=$1 AND p.name=$2) AS allowed", actor.user_id, permission,
        )
        return bool(row and row['allowed'])

    async def assign_role(self, actor: Principal, target_user_id: int, role_id: int) -> None:
        if not await self.has_permission(actor, "roles.manage"):
            raise PermissionError("role assignment denied")
        if target_user_id < 1 or role_id < 1:
            raise ValueError("invalid target")
        await self._db.execute(
            "INSERT INTO hub_user_roles(user_id,role_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
            target_user_id, role_id,
        )

    async def replace_role_permissions(self, actor: Principal, role_id: int, permission_ids: list[int]) -> None:
        if not await self.has_permission(actor, "roles.manage"):
            raise PermissionError("role update denied")
        if role_id < 1 or any(i < 1 for i in permission_ids):
            raise ValueError("invalid role or permission")
        async with self._db.transaction() as conn:
            await conn.execute("DELETE FROM hub_role_permissions WHERE role_id=$1", role_id)
            for permission_id in set(permission_ids):
                await conn.execute(
                    "INSERT INTO hub_role_permissions(role_id,permission_id) VALUES ($1,$2)",
                    role_id, permission_id,
                )
