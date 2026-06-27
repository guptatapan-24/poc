"""Model discovery — ``list_models`` from a known catalog or a ``/models`` probe.

For openai-compatible endpoints (OpenRouter/Ollama/vLLM/TGI), the standard
``GET {base_url}/models`` lists available models. For known direct providers a
static catalog is returned. Network failures degrade to the static catalog (or
an empty list) — never raise.
"""

from __future__ import annotations

from typing import List, Optional

from .resolver import ResolvedModel

_STATIC_CATALOG: dict[str, List[str]] = {
    "anthropic": ["claude-opus-4-8", "claude-sonnet-4-6", "claude-haiku-4-5-20251001"],
    "openai": ["gpt-4o", "gpt-4o-mini", "o3-mini"],
    "google": ["gemini-1.5-pro", "gemini-1.5-flash", "gemini-1.5-flash-8b"],
    "groq": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"],
}


def _probe_openai_compatible(base_url: str, api_key: Optional[str]) -> List[str]:
    import httpx

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    url = base_url.rstrip("/") + "/models"
    try:
        resp = httpx.get(url, headers=headers, timeout=10.0)
        resp.raise_for_status()
        data = resp.json().get("data", [])
        return [m["id"] for m in data if isinstance(m, dict) and "id" in m]
    except Exception:  # noqa: BLE001 — discovery never breaks a run
        return []


def list_models(resolved: ResolvedModel) -> List[str]:
    """List available model ids for the resolved credentials."""
    if resolved.engine in ("openai_compatible", "vllm") and resolved.base_url:
        probed = _probe_openai_compatible(resolved.base_url, resolved.api_key)
        if probed:
            return probed
    return _STATIC_CATALOG.get(resolved.provider.lower(), [])
