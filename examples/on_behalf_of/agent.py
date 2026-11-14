"""An agent acting for a person. What it may do = agent AND person AND holder.

Serve it behind a host that issues run tokens, or run this file with ADK_MODEL set to see the decisions locally.
"""

from adk import Agent, Identity, PermissionMap, requires
from langchain_core.tools import tool


@tool
@requires("file:read")
def read_report(name: str) -> str:
    """Read a report."""
    return f"The report {name} says all is well."


@tool
@requires("file:write")
def write_report(name: str, text: str) -> str:
    """Write a report."""
    return f"Saved {name}."


permissions = PermissionMap({"file.read": ["reader", "writer"], "file.write": ["writer"]})

agent = Agent(
    name="reports",
    prompt="You read and write reports for the person you work for. If something is denied, say so.",
    tools=[read_report, write_report],
    permissions=["file:read", "file:write"],  # the most this agent may ever do
    approvals=["file:write"],                 # a person says yes first, even when everything else allows it
    holder={"id": "ops-lead", "roles": ["writer"]},
    permission_map=permissions,
)

if __name__ == "__main__":
    # A reader, through an agent that could write, can only read. In production pass a token as `user`.
    run = agent.run("Read the report q3, then rewrite it.", user=Identity(id="dana", roles=["reader"]))
    print(run.status, run.output)
    for event in agent.events(run.id):
        if event["type"] == "authz" and event["data"]["tool"]:
            print(event["data"]["tool"], "allow" if event["data"]["allow"] else "deny", event["data"]["reason"])
