import re
from pathlib import Path

from tracecad.review_prompt import REVIEW_PROMPT

WEB_PROMPTS = Path(__file__).resolve().parents[1] / "apps/web/src/checkPrompts.ts"


def test_web_template_matches_the_published_prompt():
    template = re.search(r"export const REVIEW_PROMPT_TEMPLATE = `([^`]*)`", WEB_PROMPTS.read_text(encoding="utf-8"))
    assert template, "REVIEW_PROMPT_TEMPLATE must be a plain template literal"
    assert template[1] == REVIEW_PROMPT
