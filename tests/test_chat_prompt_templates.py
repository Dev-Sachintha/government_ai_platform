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
