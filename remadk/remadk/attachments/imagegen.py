"""Image generation — config-gated output (same pattern as vision).

Only active when the feature flag ``image_gen=true``. When off, the capability is
reported off (clean result, no crash). When on, generation is delegated to a
pluggable ``backend`` callable ``(prompt, **opts) -> bytes | str`` so RemADK has
no hard image-provider dependency — wire any provider (OpenAI images, a local
diffusion server, etc.) without touching core. With the flag on but no backend
configured, it reports unavailability cleanly rather than failing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Union

# A backend returns raw image bytes OR a URL/data-URI string.
ImageBackend = Callable[..., Union[bytes, str]]


@dataclass
class ImageResult:
    ok: bool
    generated: bool
    content: str = ""            # URL / data-URI / note
    data: Optional[bytes] = None  # raw bytes when the backend returned them
    meta: Dict[str, Any] = field(default_factory=dict)


class ImageGenerator:
    """Config-gated image generation/processing via a pluggable backend."""

    def __init__(self, backend: Optional[ImageBackend] = None, *, image_gen: bool = False) -> None:
        self._backend = backend
        self.image_gen = image_gen

    @classmethod
    def from_features(cls, backend: Optional[ImageBackend], features: Any) -> "ImageGenerator":
        return cls(backend, image_gen=bool(getattr(features, "image_gen", False)))

    def capability(self) -> Dict[str, Any]:
        return {
            "image_gen": self.image_gen,
            "backend_configured": self._backend is not None,
            "active": self.image_gen and self._backend is not None,
        }

    def generate(self, prompt: str, **opts: Any) -> ImageResult:
        if not self.image_gen:
            return ImageResult(
                ok=True,
                generated=False,
                content="[image generation disabled: set features.image_gen=true]",
                meta={"reason": "flag_off"},
            )
        if self._backend is None:
            return ImageResult(
                ok=True,
                generated=False,
                content="[no image backend configured]",
                meta={"reason": "no_backend"},
            )
        try:
            out = self._backend(prompt, **opts)
        except Exception as exc:  # noqa: BLE001 — surface as result, not a crash
            return ImageResult(ok=False, generated=False, content=f"[image generation failed: {exc}]")
        if isinstance(out, bytes):
            return ImageResult(ok=True, generated=True, data=out, content="<bytes>", meta={"bytes": len(out)})
        return ImageResult(ok=True, generated=True, content=str(out))
