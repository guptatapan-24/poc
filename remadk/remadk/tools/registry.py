"""Tool registry — name -> :class:`RemTool`, plus schema export for bind_tools."""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional

from .base import RemTool


class ToolRegistry:
    def __init__(self, tools: Optional[Iterable[RemTool]] = None) -> None:
        self._tools: Dict[str, RemTool] = {}
        for t in tools or []:
            self.register(t)

    def register(self, tool: RemTool) -> None:
        if not tool.name:
            raise ValueError("tool missing name")
        self._tools[tool.name] = tool

    def add_many(self, tools: Iterable[RemTool]) -> None:
        for t in tools:
            self.register(t)

    def get(self, name: str) -> Optional[RemTool]:
        return self._tools.get(name)

    def names(self) -> List[str]:
        return list(self._tools)

    def all(self) -> List[RemTool]:
        return list(self._tools.values())

    def openai_schemas(self) -> List[dict]:
        """Tool definitions for ``model.bind_tools(...)`` (OpenAI function shape)."""
        return [t.to_openai_schema() for t in self._tools.values()]

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools
