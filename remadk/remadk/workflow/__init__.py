"""Workflow — deterministic control flow (ordered Chain, sub-agent DAG).

Use these when ``mode="chain"`` determinism is wanted instead of an open loop.
"""

from .chain import Chain
from .graph import WorkflowGraph

__all__ = ["Chain", "WorkflowGraph"]
