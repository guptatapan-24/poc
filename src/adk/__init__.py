"""ADK: build any agent from one file, on LangChain deepagents, with telemetry and authn/authz built in."""

from .agent import Agent
from .authz import Decision, Identity, PermissionMap, PolicyDecider, Principal, needs_approval, requires
from .context import Plan, RunRecord
from .errors import AuthError, ConfigError
from .spec import AgentSpec
from .telemetry import JsonlSink, OtelSink, TelemetrySink

__all__ = ["Agent", "AgentSpec", "AuthError", "ConfigError", "Decision", "Identity", "JsonlSink", "OtelSink",
           "PermissionMap", "Plan", "PolicyDecider", "Principal", "RunRecord", "TelemetrySink", "needs_approval",
           "requires"]
__version__ = "0.2.0"
