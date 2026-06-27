"""Attachments — ingestion (bytes->text->chunks->summary) + config-gated vision/image."""

from .imagegen import ImageGenerator, ImageResult
from .ingestion import (
    Attachment,
    AttachmentIngestor,
    IngestedAttachment,
    attach_to_ctx,
    chunk_text,
    read_attachment,
    read_attachment_tool,
)
from .vision import VisionAnalyzer, VisionResult, image_url_block, model_supports_vision

__all__ = [
    "Attachment",
    "AttachmentIngestor",
    "IngestedAttachment",
    "attach_to_ctx",
    "chunk_text",
    "read_attachment",
    "read_attachment_tool",
    "VisionAnalyzer",
    "VisionResult",
    "image_url_block",
    "model_supports_vision",
    "ImageGenerator",
    "ImageResult",
]
