"""Regression tests for math-template language selection and scanned PDF OCR."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT_APP = ROOT / "chat_app.py"


def _language_helper():
    tree = ast.parse(CHAT_APP.read_text(encoding="utf-8"))
    node = next(
        item for item in tree.body
        if isinstance(item, ast.FunctionDef)
        and item.name == "_response_language_instruction"
    )
    module = ast.Module(body=[node], type_ignores=[])
    namespace = {"re": re}
    exec(compile(module, str(CHAT_APP), "exec"), namespace)
    return namespace[node.name]


def test_sinhala_source_document_forces_sinhala_reply():
    helper = _language_helper()
    result = helper(
        "Act as an advanced mathematics tutor. Reply in the same language.",
        "[Attached PDF] ගණිතය - ප්‍රශ්න පත්‍රය",
    )
    assert "entirely in Sinhala" in result
    assert "Spanish" in result


def test_explicit_english_request_overrides_sinhala_attachment():
    helper = _language_helper()
    result = helper(
        "Please answer in English.",
        "[Attached PDF] සිංහල ගණිත ප්‍රශ්න පත්‍රය",
    )
    assert "entirely in English" in result


def test_scanned_pdf_ocr_fallback_is_present():
    source = CHAT_APP.read_text(encoding="utf-8")
    assert "import pypdfium2 as pdfium" in source
    assert "llm.vision_ready(llm_cfg, vision_model)" in source
    assert "Transcribe this mathematics exam page faithfully" in source
