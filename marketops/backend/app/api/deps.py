"""Request dependencies. Identity is a demo header (X-User) checked against the users table: enough to show role-based
approval rules, not a production authentication scheme (see docs/architecture.md)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User


async def db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessions() as s:
        yield s


async def current_user(x_user: str | None = Header(default=None), s: AsyncSession = Depends(db)) -> User:
    if not x_user:
        raise HTTPException(401, {"error": "unauthenticated", "detail": "Send the X-User header."})
    user = (await s.execute(select(User).where(User.username == x_user))).scalar_one_or_none()
    if user is None:
        raise HTTPException(401, {"error": "unknown_user", "detail": f"Unknown user {x_user}."})
    return user


def require_role(*roles: str):
    async def check(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, {"error": "forbidden", "detail": f"{user.username} ({user.role}) may not do this."})
        return user
    return check
