"""Guard between verified session and app capabilities."""
from __future__ import annotations

from .access_control import AccessControl
from .user_handler import Principal, UserHandler


class Guard:
    def __init__(self, users: UserHandler, access: AccessControl):
        self._users = users
        self._access = access

    async def require(self, token: str, permission: str) -> Principal:
        if not token or not permission:
            raise PermissionError("access denied")
        try:
            principal = await self._users.validate(token)
            if principal is None or not await self._access.has_permission(principal, permission):
                raise PermissionError("access denied")
            return principal
        except PermissionError:
            raise
        except Exception:
            # Database outage must never become access granted.
            raise PermissionError("access denied") from None
