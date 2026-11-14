"""The pure decision logic. The same matrix runs through the real graph in test_permissions_e2e.py."""

import pytest

from adk.authz import Authorizer, Decision, Identity, PermissionMap, Principal, ToolInfo, local_decision, requires, declared_requirements
from langchain_core.tools import tool

AGENT_READ = Identity(id="agent", permissions=["file:read"])
AGENT_ALL = Identity(id="agent", permissions=["file:read", "file:write"])
PMAP = PermissionMap({"file.read": ["reader", "writer", "admin"], "file.write": ["writer", "admin"]})


@pytest.mark.parametrize("agent,human,holder,permission,allow,subject", [
    # super admin + read-only agent = read only
    (AGENT_READ, Identity(id="root", roles=["admin"], permissions=["*"]), Identity(id="h", roles=["admin"]), "file:write", False, "agent"),
    (AGENT_READ, Identity(id="root", roles=["admin"], permissions=["*"]), Identity(id="h", roles=["admin"]), "file:read", True, None),
    # read-only human + full agent = read only
    (AGENT_ALL, Identity(id="r", roles=["reader"]), Identity(id="h", roles=["admin"]), "file:write", False, "human"),
    (AGENT_ALL, Identity(id="r", roles=["reader"]), Identity(id="h", roles=["admin"]), "file:read", True, None),
    # the holder cannot pass on what they do not hold
    (AGENT_ALL, Identity(id="w", roles=["writer"]), Identity(id="h", roles=["reader"]), "file:write", False, "holder"),
    # autonomous: agent AND holder
    (AGENT_ALL, None, Identity(id="h", roles=["writer"]), "file:write", True, None),
    (AGENT_ALL, None, Identity(id="h", roles=["reader"]), "file:write", False, "holder"),
    # a human with no role has nothing
    (AGENT_ALL, Identity(id="n"), Identity(id="h", roles=["admin"]), "file:read", False, "human"),
    # deny wins over any grant
    (Identity(id="a", permissions=["*"], denied=["file:write"]), Identity(id="w", roles=["writer"]), Identity(id="h", roles=["admin"]), "file:write", False, "agent"),
    (AGENT_ALL, Identity(id="w", roles=["writer"], denied=["file:*"]), Identity(id="h", roles=["admin"]), "file:read", False, "human"),
    (AGENT_ALL, Identity(id="w", roles=["writer"]), Identity(id="h", roles=["admin"], denied=["file:write"]), "file:write", False, "holder"),
])
def test_matrix(agent, human, holder, permission, allow, subject):
    d = local_decision(Principal(agent=agent, human=human, holder=holder), permission, PMAP)
    assert d.allow is allow and d.subject == subject
    assert d.reason


def test_map_never_widens_the_agent():
    agent = Identity(id="agent", roles=["admin"], permissions=[])
    assert not local_decision(Principal(agent=agent), "file:read", PMAP).allow


def test_allowances_and_dot_colon_are_the_same():
    pmap = PermissionMap({}, allowances={"alice": ["report.write"]})
    p = Principal(agent=Identity(id="a", permissions=["report:*"]), human=Identity(id="alice"))
    assert local_decision(p, "report:write", pmap).allow
    assert local_decision(p, "report.write", pmap).allow


def test_requires_either_side_of_tool():
    @requires("file:write")
    @tool
    def above(x: str) -> str:
        """doc"""
        return x

    @tool
    @requires("file.write")
    def below(x: str) -> str:
        """doc"""
        return x

    @requires("a:b", "c:d")
    def plain(x: str) -> str:
        return x

    assert declared_requirements(above) == ["file:write"]
    assert declared_requirements(below) == ["file:write"]
    assert declared_requirements(plain) == ["a:b", "c:d"]


async def test_undeclared_tools_only_denied_once_a_map_is_set():
    p = Principal(agent=Identity(id="a"))
    d, _ = await Authorizer().check_tool(p, "anything")
    assert d.allow
    d, _ = await Authorizer(permission_map=PermissionMap({})).check_tool(p, "anything")
    assert not d.allow and d.reason == "undeclared_tool"


async def test_builtin_requirements_apply_with_a_map_and_a_named_permission_tool():
    authz = Authorizer(permission_map=PermissionMap({"file.read": ["r"]}))
    allowed = Principal(agent=Identity(id="a", permissions=["fs:read", "file:read"]), human=Identity(id="h", permissions=["fs:read"], roles=["r"]))
    assert (await authz.check_tool(allowed, "ls"))[0].allow
    assert not (await authz.check_tool(allowed, "write_file"))[0].allow
    assert (await authz.check_tool(allowed, "task"))[0].allow
    assert (await authz.check_tool(allowed, "file.read"))[0].allow  # a tool named like the map's key


async def test_requires_applies_without_a_map():
    authz = Authorizer(tools={"save": ToolInfo("save", "custom", ["file:write"])})
    assert not (await authz.check_tool(Principal(agent=Identity(id="a")), "save"))[0].allow
    ok = Principal(agent=Identity(id="a", permissions=["file:write"]))
    assert (await authz.check_tool(ok, "save"))[0].allow


async def test_revoked_holder_pauses():
    authz = Authorizer(revoked={"h"})
    p = Principal(agent=Identity(id="a"), holder=Identity(id="h"))
    d = await authz.check_run(p)
    assert not d.allow and d.pause and d.reason == "holder_removed"
    d, _ = await authz.check_tool(p, "x")
    assert d.pause


async def test_expired_human_pauses():
    authz = Authorizer(now=lambda: 100.0)
    p = Principal(agent=Identity(id="a"), human=Identity(id="u", expires_at=99.0))
    assert (await authz.check_run(p)).reason == "human_token_expired"


class Remote:
    def __init__(self, answer=None, boom=False):
        self.answer, self.boom, self.asked = answer, boom, []

    async def decide(self, principal, permission, tool):
        self.asked.append((permission, tool))
        if self.boom:
            raise RuntimeError("down")
        return self.answer


async def test_decider_speaks_for_people_but_never_widens_the_agent():
    tools = {"save": ToolInfo("save", "custom", ["file:write"])}
    remote = Remote(Decision(allow=True, reason="host says yes"))
    authz = Authorizer(decider=remote, tools=tools)
    person_without_local_grants = Principal(agent=Identity(id="a", permissions=["file:write"]), human=Identity(id="u"))
    assert (await authz.check_tool(person_without_local_grants, "save"))[0].allow
    assert remote.asked == [("file:write", "save")]

    remote.asked.clear()
    agent_without = Principal(agent=Identity(id="a"), human=Identity(id="u"))
    d, _ = await authz.check_tool(agent_without, "save")
    assert not d.allow and d.subject == "agent" and remote.asked == []  # the host is not even asked


async def test_decider_deny_and_pause_and_failure():
    tools = {"save": ToolInfo("save", "custom", ["file:write"])}
    p = Principal(agent=Identity(id="a", permissions=["file:write"]), human=Identity(id="u"))
    deny = Authorizer(decider=Remote(Decision(allow=False, reason="no", subject="policy")), tools=tools)
    assert not (await deny.check_tool(p, "save"))[0].allow
    gone = Authorizer(decider=Remote(Decision(allow=False, reason="holder_removed", subject="holder", pause=True)))
    assert (await gone.check_run(p)).pause
    broken = Authorizer(decider=Remote(boom=True), tools=tools)
    d, _ = await broken.check_tool(p, "save")
    assert not d.allow and d.reason == "decider_error:RuntimeError"


async def test_a_local_deny_beats_a_decider_yes():
    tools = {"save": ToolInfo("save", "custom", ["file:write"])}
    p = Principal(agent=Identity(id="a", permissions=["file:write"]), human=Identity(id="u", denied=["file:write"]))
    authz = Authorizer(decider=Remote(Decision(allow=True, reason="yes")), tools=tools)
    d, _ = await authz.check_tool(p, "save")
    assert not d.allow and d.subject == "human"
