"""Learning loop — retrieve-before-execute, write-after.

**Before** a run, retrieve similar past episodes and turn them into guidance
("approach Y failed, Z worked"). **After** a run, write the new episode. Over
repeated task types this measurably reduces false starts with no retraining.
"""

from __future__ import annotations

from typing import List, Optional

from .episodic import EpisodicMemory


class LearningLoop:
    def __init__(
        self,
        memory: Optional[EpisodicMemory] = None,
        *,
        k: int = 3,
        min_score: float = 0.05,
    ) -> None:
        # An empty EpisodicMemory is falsy (len==0) — guard with ``is None``.
        self.memory = memory if memory is not None else EpisodicMemory()
        self.k = k
        self.min_score = min_score

    def guidance(self, goal: str) -> str:
        """Prompt block of relevant prior episodes (empty when none qualify)."""
        hits = [
            (ep, s) for ep, s in self.memory.retrieve(goal, k=self.k) if s >= self.min_score
        ]
        if not hits:
            return ""
        lines: List[str] = []
        for ep, score in hits:
            hint = "" if ep.success else "  (this approach failed — avoid it)"
            lines.append(f"- {ep.one_line()}{hint}")
        body = "\n".join(lines)
        return (
            "[LEARNED FROM PAST SIMILAR TASKS]\n"
            "Use these prior outcomes to plan; repeat what worked, avoid what failed.\n"
            f"{body}"
        )

    def record(
        self,
        goal: str,
        *,
        outcome: str = "",
        success: bool = True,
        steps: int = 0,
        tools_used: Optional[List[str]] = None,
    ) -> None:
        self.memory.record(
            goal,
            outcome=outcome,
            success=success,
            steps=steps,
            tools_used=tools_used,
        )
