"""Regression tests for AI Workspace quick prompt templates."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CHAT_APP = ROOT / "chat_app.py"


def _prompt_templates():
    tree = ast.parse(CHAT_APP.read_text(encoding="utf-8"))
    assignment = next(
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "PROMPT_TEMPLATES"
                for target in node.targets)
    )
    return ast.literal_eval(assignment.value)


def test_advanced_math_template_is_available_and_substantive():
    templates = _prompt_templates()
    title = "🧮 Advanced Mathematics & Calculations"
    assert title in templates
    prompt = templates[title].lower()
    for topic in ("step-by-step", "differentiation", "integration", "matrices",
                  "probability", "statistics", "final answer", "same language"):
        assert topic in prompt


def test_quick_template_selector_uses_shared_template_catalog():
    source = CHAT_APP.read_text(encoding="utf-8")
    assert '"Quick Prompt Templates", list(PROMPT_TEMPLATES.keys())' in source
    assert "PROMPT_TEMPLATES[chosen_tpl]" in source



def test_math_mode_solves_attached_paper_and_uses_question_language():
    source = CHAT_APP.read_text(encoding="utf-8")
    assert "ADVANCED MATHEMATICS MODE (highest priority)" in source
    assert "solve the question(s) visible in it" in source
    assert "Answer entirely in Sinhala" in source
    assert "history = [] if is_math_template else messages[-8:]" in source
    assert "Please read the attached mathematics paper" in source


def test_scanned_pdf_uses_vision_ocr_fallback():
    source = CHAT_APP.read_text(encoding="utf-8")
    assert "import pypdfium2 as pdfium" in source
    assert "page.render(scale=2.0)" in source
    assert "llm.describe_image(" in source
    assert "Transcribe every visible question" in source
    assert "No readable text was extracted from this PDF" in source
