import base64

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from remadk import (
    Attachment,
    AttachmentIngestor,
    ImageGenerator,
    ToolContext,
    VisionAnalyzer,
    attach_to_ctx,
)
from remadk.attachments import chunk_text, image_url_block, model_supports_vision, read_attachment
from remadk.config.models import FeatureFlags


# --- ingestion ----------------------------------------------------------------
def test_text_extraction_and_chunking():
    ing = AttachmentIngestor(chunk_size=10, overlap=2)
    att = Attachment(name="notes.md", mime="text/markdown", data=b"hello world this is text")
    out = ing.ingest(att)
    assert out.text == "hello world this is text"
    assert out.meta["chars"] == 24
    assert len(out.chunks) > 1
    assert out.summary  # deterministic non-empty summary


def test_chunk_overlap():
    chunks = chunk_text("abcdefghij", chunk_size=4, overlap=1)
    assert chunks == ["abcd", "defg", "ghij", "j"]


def test_pretextracted_text_used():
    ing = AttachmentIngestor()
    out = ing.ingest(Attachment(name="x.bin", text="already extracted"))
    assert out.text == "already extracted"


def test_binary_unknown_described_not_crashed():
    ing = AttachmentIngestor()
    out = ing.ingest(Attachment(name="blob.dat", mime="application/octet-stream", data=b"\x00\x01\x02\xff\xfe"))
    assert "binary attachment" in out.text


def test_pdf_failsoft_without_lib():
    ing = AttachmentIngestor()
    out = ing.ingest(Attachment(name="doc.pdf", mime="application/pdf", data=b"%PDF-1.4 not real"))
    # pypdf may or may not be installed; either real text or a clean placeholder, never a crash
    assert isinstance(out.text, str) and out.text


def test_model_summarizer_used(fm):
    ing = AttachmentIngestor(model=fm(AIMessage(content="A crisp summary.")))
    out = ing.ingest(Attachment(name="a.txt", data=b"long body of text here"))
    assert out.summary == "A crisp summary."


def test_read_attachment_tool_lists_and_reads():
    ctx = ToolContext()
    ing = AttachmentIngestor(chunk_size=8, overlap=0)
    attach_to_ctx(ctx, ing.ingest_many([Attachment(name="a.txt", data=b"0123456789abc")]))
    # list mode
    listing = read_attachment.invoke(ctx, {})
    assert "a.txt" in listing.content
    # full read
    full = read_attachment.invoke(ctx, {"name": "a.txt"})
    assert full.content == "0123456789abc"
    # one chunk
    c0 = read_attachment.invoke(ctx, {"name": "a.txt", "chunk": 0})
    assert c0.content == "01234567" and c0.meta["total"] == 2
    # missing
    miss = read_attachment.invoke(ctx, {"name": "nope"})
    assert miss.ok is False


def test_read_attachment_empty_store():
    out = read_attachment.invoke(ToolContext(), {})
    assert out.ok is False


# --- vision (config-gated) ----------------------------------------------------
def test_vision_capability_detection():
    assert model_supports_vision("gpt-4o") is True
    assert model_supports_vision("claude-opus-4-8") is True
    assert model_supports_vision("text-embedding-3") is False


def test_image_url_block_from_bytes_and_url():
    b = image_url_block(b"\x89PNG", mime="image/png")
    assert b["image_url"]["url"].startswith("data:image/png;base64,")
    assert base64.b64decode(b["image_url"]["url"].split(",", 1)[1]) == b"\x89PNG"
    u = image_url_block("https://x/y.png")
    assert u["image_url"]["url"] == "https://x/y.png"


def test_vision_disabled_reports_off_no_crash():
    va = VisionAnalyzer(model=None, vision_supported=False)
    r = va.analyze(b"img")
    assert r.ok is True and r.capable is False
    assert "vision disabled" in r.content
    assert va.capability()["active"] is False


def test_vision_model_incapable_reported():
    va = VisionAnalyzer(model=object(), vision_supported=True, model_name="text-embedding-3")
    r = va.analyze(b"img")
    assert r.capable is False and "not vision-capable" in r.content


def test_vision_enabled_analyzes(fm):
    seen = []

    class M:
        def invoke(self, messages):
            seen.append(messages)
            return AIMessage(content="A cat on a mat.")

    va = VisionAnalyzer(model=M(), vision_supported=True, model_name="gpt-4o")
    r = va.analyze(b"\x89PNG", prompt="What is this?")
    assert r.ok and r.capable and r.content == "A cat on a mat."
    # built a multimodal HumanMessage with text + image_url blocks
    msg = seen[0][0]
    assert isinstance(msg, HumanMessage)
    kinds = [b["type"] for b in msg.content]
    assert kinds == ["text", "image_url"]


def test_vision_from_features():
    va = VisionAnalyzer.from_features(object(), FeatureFlags(vision_supported=True), model_name="gemini-1.5-pro")
    assert va.capability()["active"] is True


# --- image generation (config-gated) ------------------------------------------
def test_imagegen_disabled_reports_off():
    g = ImageGenerator(backend=lambda p, **k: b"x", image_gen=False)
    r = g.generate("a sunset")
    assert r.ok and r.generated is False and "disabled" in r.content


def test_imagegen_no_backend():
    g = ImageGenerator(image_gen=True)
    r = g.generate("a sunset")
    assert r.generated is False and "no image backend" in r.content


def test_imagegen_backend_bytes_and_url():
    gb = ImageGenerator(backend=lambda p, **k: b"PNGDATA", image_gen=True)
    rb = gb.generate("x")
    assert rb.generated and rb.data == b"PNGDATA" and rb.meta["bytes"] == 7
    gu = ImageGenerator(backend=lambda p, **k: "https://img/abc.png", image_gen=True)
    ru = gu.generate("x")
    assert ru.generated and ru.content == "https://img/abc.png"


def test_imagegen_backend_failure_failsoft():
    def boom(p, **k):
        raise RuntimeError("api down")

    g = ImageGenerator(backend=boom, image_gen=True)
    r = g.generate("x")
    assert r.ok is False and "failed" in r.content
