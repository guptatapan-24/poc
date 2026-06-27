"""RemADK — a generic, batteries-included agent framework on LangGraph.

Zero Django dependency. Import ``remadk`` (+ optionally ``remtools``) to get a
complete agent ecosystem: loop, Master/sub-agents, config, observability,
credentials, memory, skills, persistence, streaming/metrics, cron/daemon,
attachments/vision, pluggable storage and A2A interop (plan steps 1-13). The
RemTools toolkits + eval harness (steps 14-15) land in later phases.
"""

from __future__ import annotations

__version__ = "0.0.1"

from .a2a import (
    A2AClient,
    A2AServer,
    AgentCard,
    Artifact,
    RemoteAgent,
    Task,
    TaskState,
    build_agent_card,
    make_asgi_app,
)
from .agent import (
    Agent,
    Master,
    SubAgentRegistry,
    Supervisor,
    get_plan,
    make_planner,
    result_text,
)
from .mcp import connect_mcp
from .workflow import Chain, WorkflowGraph
from .attachments import (
    Attachment,
    AttachmentIngestor,
    ImageGenerator,
    IngestedAttachment,
    VisionAnalyzer,
    attach_to_ctx,
    read_attachment_tool,
)
from .config import RemADKConfig, load_config
from .eval import EvalCase, EvalReport, run_eval
from .activity import ActivityLog, get_activity_log
from .compaction import HistoryCompactor
from .daemon import BackgroundDaemon
from .schedule import CronExpr, CronJob, CronScheduler
from .memory import EpisodicMemory, LearningLoop, LongTermMemory, ShortTermMemory
from .observability import bootstrap_observability
from .persistence import make_checkpointer
from .runner import run_batch, run_master, run_master_result
from .skills import Skill, SkillAutogen, SkillRegistry, import_agentskill
from .storage import CompositeStorage, LocalStorage, StorageProvider, make_storage
from .streaming import EventStream, InMemorySink
from .tools import RemTool, ToolContext, ToolResult, tool

__all__ = [
    "Master",
    "Agent",
    "SubAgentRegistry",
    "Supervisor",
    "make_planner",
    "get_plan",
    "connect_mcp",
    "Chain",
    "WorkflowGraph",
    "result_text",
    "tool",
    "RemTool",
    "ToolContext",
    "ToolResult",
    "run_master",
    "run_master_result",
    "run_batch",
    "load_config",
    "RemADKConfig",
    "EpisodicMemory",
    "LearningLoop",
    "LongTermMemory",
    "ShortTermMemory",
    "Skill",
    "SkillRegistry",
    "SkillAutogen",
    "import_agentskill",
    "make_checkpointer",
    "HistoryCompactor",
    "EventStream",
    "InMemorySink",
    "ActivityLog",
    "get_activity_log",
    "bootstrap_observability",
    "CronScheduler",
    "CronExpr",
    "CronJob",
    "BackgroundDaemon",
    "Attachment",
    "AttachmentIngestor",
    "IngestedAttachment",
    "attach_to_ctx",
    "read_attachment_tool",
    "VisionAnalyzer",
    "ImageGenerator",
    "StorageProvider",
    "LocalStorage",
    "CompositeStorage",
    "make_storage",
    "A2AServer",
    "A2AClient",
    "RemoteAgent",
    "AgentCard",
    "build_agent_card",
    "make_asgi_app",
    "Task",
    "TaskState",
    "Artifact",
    "EvalCase",
    "EvalReport",
    "run_eval",
    "__version__",
]
