"""Browser toolkit — ``browse`` (fetch rendered page text), Playwright-backed.

Opt-in and heavy: needs the ``browser`` extra (``uv add 'remtools[browser]'`` +
``playwright install chromium``). The factory raises a clear, actionable error if
Playwright is absent, so a missing extra is obvious rather than a late crash.
Anti-detection/stealth and CAPTCHA bypass are explicitly out of scope.
"""

from __future__ import annotations

from typing import List

from remadk.tools.base import RemTool, ToolContext, ToolResult, tool

__all__ = ["browser_tools"]


def _require_playwright() -> None:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError as exc:
        raise ImportError(
            "The 'browser' toolkit needs Playwright. Install with: "
            "uv add 'remtools[browser]' && playwright install chromium"
        ) from exc


def browser_tools(*, headless: bool = True, timeout_ms: int = 30_000) -> List[RemTool]:
    _require_playwright()

    @tool(
        name="browse",
        description="Open a URL in a headless browser and return the page's visible text.",
    )
    def browse(ctx: ToolContext, url: str) -> ToolResult:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=headless)
            try:
                page = browser.new_page()
                page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
                text = page.inner_text("body")
            finally:
                browser.close()
        return ToolResult.success(text.strip())

    return [browse]
