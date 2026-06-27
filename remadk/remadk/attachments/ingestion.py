"""Attachment ingestion — bytes -> text -> chunks -> summary (no Django).

A no-Django port of VibeCoder's ``FileIngestionService`` idea: take a raw file
(bytes + mime/name) and produce model-ready context — extracted text, overlapping
chunks, and a short summary. Text/markdown/json/csv/code are decoded natively
with zero deps; PDF/DOCX use ``pypdf``/``python-docx`` **if installed** and
**fail soft** (a clear placeholder, never a crash) when they are not — matching
the framework's fail-open discipline.

The ``read_attachment`` tool exposes ingested attachments to an agent lazily
(by name, optionally one chunk at a time) via ``ctx.extras['attachments']`` so a
large file never bloats the prompt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ..tools.base import RemTool, ToolContext, ToolResult, tool

# Extensions we decode straight as UTF-8 text (zero deps).
_TEXT_EXTS = {
    "txt", "md", "markdown", "rst", "csv", "tsv", "json", "yaml", "yml", "toml",
    "log", "ini", "cfg", "html", "htm", "xml", "py", "js", "ts", "tsx", "jsx",
    "java", "go", "rs", "rb", "c", "h", "cpp", "css", "sh", "sql",
}
_TEXT_MIME_PREFIXES = ("text/",)
_TEXT_MIME_EXACT = {"application/json", "application/xml", "application/x-yaml"}


@dataclass
class Attachment:
    """A raw inbound file. Provide ``data`` (bytes) and/or pre-extracted ``text``."""

    name: str
    mime: str = ""
    data: Optional[bytes] = None
    text: Optional[str] = None

    @property
    def ext(self) -> str:
        return self.name.rsplit(".", 1)[-1].lower() if "." in self.name else ""


@dataclass
class IngestedAttachment:
    name: str
    mime: str
    text: str
    chunks: List[str] = field(default_factory=list)
    summary: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)


def _is_text(att: Attachment) -> bool:
    if att.ext in _TEXT_EXTS:
        return True
    mime = (att.mime or "").lower()
    return mime in _TEXT_MIME_EXACT or any(mime.startswith(p) for p in _TEXT_MIME_PREFIXES)


def _extract_pdf(data: bytes) -> Optional[str]:
    try:
        import io

        from pypdf import PdfReader  # type: ignore
    except Exception:  # noqa: BLE001 — optional dep absent
        return None
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:  # noqa: BLE001 — corrupt/encrypted -> fail soft
        return None


def _extract_docx(data: bytes) -> Optional[str]:
    try:
        import io

        import docx  # type: ignore  (python-docx)
    except Exception:  # noqa: BLE001
        return None
    try:
        document = docx.Document(io.BytesIO(data))
        return "\n".join(p.text for p in document.paragraphs)
    except Exception:  # noqa: BLE001
        return None


def chunk_text(text: str, *, chunk_size: int = 2000, overlap: int = 200) -> List[str]:
    """Split text into overlapping fixed-size chunks (char-based, dependency-free)."""
    if chunk_size <= 0:
        return [text] if text else []
    overlap = max(0, min(overlap, chunk_size - 1))
    step = chunk_size - overlap
    chunks: List[str] = []
    i = 0
    while i < len(text):
        chunks.append(text[i : i + chunk_size])
        i += step
    return chunks


class AttachmentIngestor:
    """Turns raw attachments into extracted text + chunks + a short summary."""

    def __init__(
        self,
        *,
        chunk_size: int = 2000,
        overlap: int = 200,
        summary_chars: int = 400,
        summarizer: Optional[Callable[[str], str]] = None,
        model: Any = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.overlap = overlap
        self.summary_chars = summary_chars
        self._summarizer = summarizer
        self._model = model

    def extract_text(self, att: Attachment) -> str:
        """Best-effort text extraction; never raises — returns a placeholder instead."""
        if att.text is not None:
            return att.text
        if att.data is None:
            return ""
        if _is_text(att):
            return att.data.decode("utf-8", errors="replace")
        if att.ext == "pdf" or att.mime == "application/pdf":
            got = _extract_pdf(att.data)
            return got if got is not None else f"[pdf text extraction unavailable: install pypdf — {len(att.data)} bytes]"
        if att.ext == "docx" or "wordprocessingml" in (att.mime or ""):
            got = _extract_docx(att.data)
            return got if got is not None else f"[docx text extraction unavailable: install python-docx — {len(att.data)} bytes]"
        # Unknown type: try UTF-8, else describe it (binary).
        decoded = att.data.decode("utf-8", errors="replace")
        printable = sum(c.isprintable() or c.isspace() for c in decoded[:512])
        if decoded and printable / max(1, len(decoded[:512])) > 0.85:
            return decoded
        return f"[binary attachment: {len(att.data)} bytes, mime={att.mime or 'unknown'}]"

    def summarize(self, text: str) -> str:
        if not text:
            return ""
        if self._summarizer is not None:
            return self._summarizer(text)
        if self._model is not None:
            try:
                from langchain_core.messages import HumanMessage, SystemMessage

                ai = self._model.invoke(
                    [
                        SystemMessage(content="Summarize the document in 2-3 sentences."),
                        HumanMessage(content=text[:8000]),
                    ]
                )
                content = getattr(ai, "content", "")
                if isinstance(content, str) and content.strip():
                    return content.strip()
            except Exception:  # noqa: BLE001 — fail soft to deterministic summary
                pass
        head = " ".join(text.split())[: self.summary_chars]
        return head + ("…" if len(text) > self.summary_chars else "")

    def ingest(self, att: Attachment) -> IngestedAttachment:
        text = self.extract_text(att)
        chunks = chunk_text(text, chunk_size=self.chunk_size, overlap=self.overlap)
        return IngestedAttachment(
            name=att.name,
            mime=att.mime,
            text=text,
            chunks=chunks,
            summary=self.summarize(text),
            meta={"chars": len(text), "chunk_count": len(chunks)},
        )

    def ingest_many(self, atts: List[Attachment]) -> List[IngestedAttachment]:
        return [self.ingest(a) for a in atts]


def attach_to_ctx(ctx: ToolContext, items: List[IngestedAttachment]) -> None:
    """Register ingested attachments on a ctx so ``read_attachment`` can reach them."""
    store: Dict[str, IngestedAttachment] = ctx.extras.setdefault("attachments", {})
    for it in items:
        store[it.name] = it


@tool(
    name="read_attachment",
    description=(
        "Read an ingested attachment's text by name. Optionally pass a 0-based "
        "chunk index to read one chunk of a large file. Call with no name to list "
        "available attachments."
    ),
)
def read_attachment(ctx: ToolContext, name: str = "", chunk: int = -1) -> ToolResult:
    store: Dict[str, IngestedAttachment] = ctx.extras.get("attachments", {}) or {}
    if not store:
        return ToolResult.error("No attachments available.")
    if not name:
        listing = "\n".join(
            f"- {n} ({a.mime or '?'}, {a.meta.get('chunk_count', len(a.chunks))} chunks): {a.summary}"
            for n, a in store.items()
        )
        return ToolResult.success(f"Available attachments:\n{listing}")
    item = store.get(name)
    if item is None:
        return ToolResult.error(f"No attachment named {name!r}. Have: {', '.join(store)}")
    if chunk >= 0:
        if chunk >= len(item.chunks):
            return ToolResult.error(f"{name!r} has {len(item.chunks)} chunks (0-{len(item.chunks) - 1}).")
        return ToolResult.success(item.chunks[chunk], chunk=chunk, total=len(item.chunks))
    return ToolResult.success(item.text, chars=len(item.text))


def read_attachment_tool() -> RemTool:
    """The lazy attachment-reading tool (bind onto an agent that has attachments)."""
    return read_attachment
