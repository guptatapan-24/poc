"""Who may do what. Effective permission = agent AND human AND holder; deny wins; nobody bypasses the agent.

There is deliberately no superuser concept: a human holding `*` is still cut down to what the agent holds.
"""

from __future__ import annotations

import fnmatch
import inspect
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol, runtime_checkable

from pydantic import BaseModel, Field

#: The tools deepagents adds. With a permission map they need these permissions. `task` only dispatches, and
#: every tool call inside the sub-agent goes through the same enforcement.
BUILTIN_TOOLS: dict[str, str | None] = {
    "ls": "fs:read", "read_file": "fs:read", "glob": "fs:read", "grep": "fs:read",
    "write_file": "fs:write", "edit_file": "fs:write", "delete": "fs:write", "execute": "shell:execute", "task": None,
}
INTERNAL_TOOLS = {"goal_done"}
#: A host's decider is asked this at the start of every turn: can this run go on at all?
RUN_PERMISSION = "agent:run"


def normalize(permission: str) -> str:
    """'file.read' and 'file:read' are the same permission."""
    return permission.strip().replace(".", ":")


def _granted(patterns: Iterable[str], permission: str) -> bool:
    return any(fnmatch.fnmatchcase(permission, normalize(p)) for p in patterns)


class Identity(BaseModel):
    """One party in a run. `permissions` come from its token or the host; a map adds those of its roles."""

    id: str
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    denied: list[str] = Field(default_factory=list)
    expires_at: float | None = Field(None, description="When the token that proved this identity runs out.")


class Principal(BaseModel):
    """Who a run acts as. No `human` means autonomous: agent AND holder."""

    agent: Identity
    human: Identity | None = None
    holder: Identity | None = None
    delegation: str = Field("none", description="none, direct (the human's own token), act (RFC 8693) or token.")


class Decision(BaseModel):
    allow: bool
    reason: str
    subject: str | None = Field(None, description="Who decided a denial: agent, human, holder, policy.")
    pause: bool = Field(False, description="The run cannot go on at all, for example the holder is gone.")


@runtime_checkable
class PolicyDecider(Protocol):
    """A host answers checks remotely. It speaks for the human and the holder; the agent's own permissions
    from the spec stay local and always apply. Return `pause=True` when the run must stop: holder removed.
    `tool` is None on the per-turn check of `agent:run`. An exception here counts as a denial."""

    async def decide(self, principal: Principal, permission: str, tool: str | None) -> Decision: ...


class PermissionMap:
    """`PermissionMap({"file.read": ["reader", "writer"]})`: which roles grant which permission.

    `tools` says what a tool requires; `allowances` gives an identity id direct permissions. Once a map is set,
    a tool with no declared requirement is denied.
    """

    def __init__(self, roles: dict[str, list[str]] | None = None, *, tools: dict[str, str | list[str]] | None = None,
                 allowances: dict[str, list[str]] | None = None) -> None:
        self.roles = {normalize(p): set(r) for p, r in (roles or {}).items()}
        self.tools = {t: [normalize(p) for p in ([v] if isinstance(v, str) else v)] for t, v in (tools or {}).items()}
        self.allowances = {i: [normalize(p) for p in v] for i, v in (allowances or {}).items()}

    def grants(self, identity: Identity) -> set[str]:
        out = {normalize(p) for p in identity.permissions} | set(self.allowances.get(identity.id, ()))
        out |= {p for p, roles in self.roles.items() if roles & set(identity.roles)}
        return out


def requires(*permissions: str) -> Callable[[Any], Any]:
    """`@requires("file:write")` on a function or a tool. All listed permissions are needed."""
    needed = [normalize(p) for p in permissions]

    def mark(target: Any) -> Any:
        if hasattr(target, "metadata") and hasattr(target, "name"):  # a BaseTool: @requires above @tool
            target.metadata = {**(target.metadata or {}), "adk_requires": needed}
        else:
            target.__adk_requires__ = needed
        return target

    return mark


def needs_approval(target: Any) -> Any:
    """`@needs_approval` on a function or a tool: a person says yes before each call (an "always" answer remembers the
    yes for that thread). Permissions are still checked: a yes never grants what the parties lack."""
    if hasattr(target, "metadata") and hasattr(target, "name"):
        target.metadata = {**(target.metadata or {}), "adk_needs_approval": True}
    else:
        target.__adk_needs_approval__ = True
    return target


#: Tool metadata keys that mean "ask a person first", ours and the common one other tool sources set.
APPROVAL_FLAGS = ("adk_needs_approval", "needs_confirmation")


def declared_approval(tool: Any) -> bool:
    """True when the tool itself asks for a person's yes before each call."""
    meta = getattr(tool, "metadata", None) or {}
    if any(meta.get(flag) for flag in APPROVAL_FLAGS):
        return True
    return any(getattr(fn, "__adk_needs_approval__", False)
               for fn in (tool, getattr(tool, "func", None), getattr(tool, "coroutine", None)))


def declared_requirements(tool: Any) -> list[str] | None:
    """What `@requires` put on this tool, whichever side of `@tool` it was written on."""
    found = (getattr(tool, "metadata", None) or {}).get("adk_requires")
    if found:
        return list(found)
    for fn in (tool, getattr(tool, "func", None), getattr(tool, "coroutine", None)):
        found = getattr(fn, "__adk_requires__", None)
        if found:
            return list(found)
    return None


def local_decision(principal: Principal, permission: str, permission_map: PermissionMap | None = None,
                   *, parties: tuple[str, ...] = ("agent", "human", "holder")) -> Decision:
    """The pure intersection. Any party's deny wins, then every party present must hold the permission."""
    perm = normalize(permission)
    present = [(p, getattr(principal, p)) for p in parties if getattr(principal, p) is not None]
    for name, identity in present:
        if _granted(identity.denied, perm):
            return Decision(allow=False, reason=f"{name}_denied:{perm}", subject=name)
    for name, identity in present:
        grants = {normalize(p) for p in identity.permissions}
        # the agent's reach is the spec alone: a map never widens it
        if name != "agent" and permission_map:
            grants = permission_map.grants(identity)
        if not _granted(grants, perm):
            return Decision(allow=False, reason=f"{name}_lacks:{perm}", subject=name)
    return Decision(allow=True, reason=f"granted:{perm}")


@dataclass
class ToolInfo:
    name: str
    source: str  # builtin, custom, mcp:<server>, subagent
    requires: list[str] | None = None
    approval: bool = False  # the tool asks for a person's yes before each call


@dataclass
class Authorizer:
    """Every tool call and every turn of one agent goes through here."""

    permission_map: PermissionMap | None = None
    decider: PolicyDecider | None = None
    tools: dict[str, ToolInfo] = field(default_factory=dict)
    revoked: set[str] = field(default_factory=set)
    now: Callable[[], float] = time.time

    def required(self, tool: str) -> tuple[list[str] | None, str | None]:
        """(permissions, why-denied). None permissions and no reason: nothing is required."""
        info = self.tools.get(tool)
        if tool in INTERNAL_TOOLS and info is None:  # a registered tool of that name gets no free pass
            return [], None
        needed = list(info.requires or []) if info else []
        if self.permission_map:
            needed += self.permission_map.tools.get(tool, [])
            if not needed and normalize(tool) in self.permission_map.roles:  # the tool is named like the permission
                needed = [normalize(tool)]
            if not needed and tool in BUILTIN_TOOLS:
                builtin = BUILTIN_TOOLS[tool]
                return ([builtin] if builtin else []), None
            if not needed:
                return None, "undeclared_tool"
        return needed, None

    def standing(self, principal: Principal) -> Decision:
        """Local check that the run may go on at all: nobody revoked, the human's proof still valid."""
        for name in ("agent", "holder", "human"):
            identity = getattr(principal, name)
            if identity is not None and identity.id in self.revoked:
                return Decision(allow=False, reason=f"{name}_removed", subject=name, pause=True)
        human = principal.human
        if human is not None and human.expires_at is not None and human.expires_at <= self.now():
            return Decision(allow=False, reason="human_token_expired", subject="human", pause=True)
        return Decision(allow=True, reason="in_good_standing")

    async def _ask_decider(self, principal: Principal, permission: str, tool: str | None) -> Decision:
        try:
            result = self.decider.decide(principal, permission, tool)  # type: ignore[union-attr]
            return await result if inspect.isawaitable(result) else result
        except Exception as e:  # noqa: BLE001 - a broken policy service fails closed
            return Decision(allow=False, reason=f"decider_error:{type(e).__name__}", subject="policy")

    async def check_run(self, principal: Principal) -> Decision:
        """Per-turn gate."""
        decision = self.standing(principal)
        if decision.allow and self.decider:
            decision = await self._ask_decider(principal, RUN_PERMISSION, None)
        return decision

    async def check_tool(self, principal: Principal, tool: str) -> tuple[Decision, list[str]]:
        """Per-call gate: (decision, the permissions it was about)."""
        decision = self.standing(principal)
        if not decision.allow:
            return decision, []
        needed, why = self.required(tool)
        if needed is None:
            return Decision(allow=False, reason=why or "denied", subject="policy"), []
        if not needed:
            return Decision(allow=True, reason="no_requirement"), []
        for permission in needed:
            parties = ("agent",) if self.decider else ("agent", "human", "holder")
            decision = local_decision(principal, permission, self.permission_map, parties=parties)
            # identities' explicit denies always count, even when a host answers for them
            if decision.allow and self.decider:
                decision = await self._ask_decider(principal, permission, tool)
            if decision.allow and self.decider:
                for name in ("human", "holder"):
                    identity = getattr(principal, name)
                    if identity is not None and _granted(identity.denied, permission):
                        decision = Decision(allow=False, reason=f"{name}_denied:{permission}", subject=name)
            if not decision.allow:
                return decision, needed
        return decision, needed

    def effective(self, principal: Principal, permissions: Iterable[str]) -> dict[str, Decision]:
        """Local answers only: for `/capabilities`, not for enforcement."""
        return {normalize(p): local_decision(principal, p, self.permission_map) for p in permissions}
