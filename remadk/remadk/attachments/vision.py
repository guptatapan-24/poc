"""Vision analysis — config-gated multimodal input.

Only active when the agent's central feature flag ``vision_supported=true``. When
it is off, the capability is **reported off** (a clean result), never a silent
failure or crash. When on, an image (bytes / data-URI / http URL / Attachment) is
sent to the model as a standard multimodal ``HumanMessage`` content list
(``image_url`` block) — the provider-neutral shape ``bind_tools``-class clients
accept.

Model capability is a separate axis from the flag: ``model_supports_vision``
heuristically checks a resolved model / model name so a non-vision model under a
``vision_supported=true`` flag is reported incapable rather than erroring.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Union

from .ingestion import Attachment

ImageInput = Union[str, bytes, Attachment]

# Substrings that indicate a vision-capable model id (best-effort, provider-broad).
_VISION_HINTS = (
    "gpt-4o", "gpt-4-vision", "gpt-4.1", "o4", "claude", "gemini", "vision",
    "llava", "-vl", "qwen-vl", "qwen2-vl", "pixtral", "internvl", "llama-3.2",
)


def model_supports_vision(model_or_name: Any) -> bool:
    """Best-effort: does this resolved model / name accept images?"""
    name = model_or_name
    for attr in ("model", "model_name"):
        if hasattr(name, attr):
            name = getattr(name, attr)
            break
    name = str(name or "").lower()
    return any(h in name for h in _VISION_HINTS)


def _data_uri(data: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def image_url_block(image: ImageInput, *, mime: str = "image/png") -> Dict[str, Any]:
    """Build the ``image_url`` content block from bytes / data-URI / URL / Attachment."""
    if isinstance(image, Attachment):
        if image.data is not None:
            return {"type": "image_url", "image_url": {"url": _data_uri(image.data, image.mime or mime)}}
        url = image.text or ""
        return {"type": "image_url", "image_url": {"url": url}}
    if isinstance(image, bytes):
        return {"type": "image_url", "image_url": {"url": _data_uri(image, mime)}}
    # str: already a data-URI or http(s) URL
    return {"type": "image_url", "image_url": {"url": image}}


@dataclass
class VisionResult:
    ok: bool
    capable: bool
    content: str
    meta: Dict[str, Any] = field(default_factory=dict)


class VisionAnalyzer:
    """Config-gated image analysis. ``vision_supported`` gates the whole path."""

    def __init__(
        self,
        model: Any = None,
        *,
        vision_supported: bool = False,
        model_name: str = "",
    ) -> None:
        self._model = model
        self.vision_supported = vision_supported
        self._model_name = model_name

    @classmethod
    def from_features(cls, model: Any, features: Any, **kw: Any) -> "VisionAnalyzer":
        return cls(model, vision_supported=bool(getattr(features, "vision_supported", False)), **kw)

    def capability(self) -> Dict[str, Any]:
        """Report the capability state without running anything (no crash path)."""
        name = self._model_name or self._model
        return {
            "vision_supported": self.vision_supported,
            "model_capable": model_supports_vision(name) if name else False,
            "active": self.vision_supported and (model_supports_vision(name) if name else bool(self._model)),
        }

    def analyze(
        self,
        image: ImageInput,
        prompt: str = "Describe this image.",
        *,
        mime: str = "image/png",
    ) -> VisionResult:
        """Analyze an image. Returns a clean off-report when gated/incapable."""
        if not self.vision_supported:
            return VisionResult(
                ok=True,
                capable=False,
                content="[vision disabled: set features.vision_supported=true to analyze images]",
                meta={"reason": "flag_off"},
            )
        name = self._model_name or self._model
        if name and not model_supports_vision(name):
            return VisionResult(
                ok=True,
                capable=False,
                content="[vision unavailable: the configured model is not vision-capable]",
                meta={"reason": "model_incapable"},
            )
        if self._model is None:
            return VisionResult(ok=False, capable=False, content="[no model configured for vision]")
        from langchain_core.messages import HumanMessage

        msg = HumanMessage(content=[{"type": "text", "text": prompt}, image_url_block(image, mime=mime)])
        try:
            ai = self._model.invoke([msg])
        except Exception as exc:  # noqa: BLE001 — surface as result, not a crash
            return VisionResult(ok=False, capable=True, content=f"[vision call failed: {exc}]")
        content = getattr(ai, "content", "")
        if isinstance(content, list):
            content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
        return VisionResult(ok=True, capable=True, content=str(content))
