"""The PR-template gate fails on an unfilled template and passes on a filled body.

BP-0105@2.0.0 rule 8: prove the enforcement can fail. The untouched template
and the malformed bodies below are copies of the reds this gate must produce,
replayed as tests. Every case runs with no network and no GitHub.

The template is the rubric a change is graded against (BP-0153@1.0.0).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "check_pr_template.py"
TEMPLATE = REPO / ".github" / "PULL_REQUEST_TEMPLATE.md"

_spec = importlib.util.spec_from_file_location("check_pr_template", SCRIPT)
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

FILLED = """\
## Intent

Add a pull request template and the gate that enforces it.

**Issue:** Closes #14

**Door:** `two-way`

**What cannot be undone:** none

**Cleanup:** `none`

**What to delete:** none

## Change

The gate reads the body and fails an empty section.

**Not done:** none

**Decisions made without the requester:** none

## System

- Blocks: scripts, workflows
- Grade: `adds`

## Verification

`uv run pytest -q` - 42 passed.
"""


def has(problems: list[str], section: str) -> bool:
    return any(p.startswith(f"{section}:") for p in problems)


def test_filled_body_passes():
    assert check.find_problems(FILLED) == []


def test_untouched_template_fails():
    problems = check.find_problems(TEMPLATE.read_text(encoding="utf-8"))
    assert has(problems, "Change")
    assert has(problems, "System")


def test_missing_section_fails():
    problems = check.find_problems(FILLED.split("## Verification")[0])
    assert "Verification: section is missing" in problems


def test_comment_only_section_fails():
    body = FILLED.replace(
        "The gate reads the body and fails an empty section.\n\n"
        "**Not done:** none\n\n"
        "**Decisions made without the requester:** none",
        "<!-- filled in later -->",
    )
    assert "Change: section is empty" in check.find_problems(body)


# The comment strip once ran after heading discovery, so a body that GitHub
# renders hidden could satisfy the gate. Both probes must fail.
def test_fully_commented_body_fails():
    body = "<!--\n" + FILLED + "-->"
    assert "the pull request body is empty" in check.find_problems(body)


def test_leading_unclosed_comment_fails():
    body = "<!--\n" + FILLED
    assert "the pull request body is empty" in check.find_problems(body)


def test_missing_issue_link_fails():
    problems = check.find_problems(FILLED.replace("Closes #14", "none"))
    assert has(problems, "Intent")


def test_invalid_door_fails():
    problems = check.find_problems(FILLED.replace("`two-way`", "`two-way` | `one-way`", 1))
    assert has(problems, "Intent")


def test_one_way_door_requires_what_cannot_be_undone():
    body = FILLED.replace("**Door:** `two-way`", "**Door:** `one-way`").replace(
        "**What cannot be undone:** none", "**What cannot be undone:**"
    )
    assert any("What cannot be undone" in p for p in check.find_problems(body))


def test_cleanup_needed_requires_what_to_delete():
    body = FILLED.replace("**Cleanup:** `none`", "**Cleanup:** `needed`").replace(
        "**What to delete:** none", "**What to delete:**"
    )
    assert any("What to delete" in p for p in check.find_problems(body))


def test_missing_not_done_fails():
    body = FILLED.replace("**Not done:** none", "**Not done:**")
    assert any("Not done" in p for p in check.find_problems(body))


def test_invalid_grade_fails():
    problems = check.find_problems(FILLED.replace("`adds`", "`adds a thing`"))
    assert has(problems, "System")


def test_missing_blocks_fails():
    problems = check.find_problems(FILLED.replace("- Blocks: scripts, workflows", "- Blocks:"))
    assert has(problems, "System")


def test_cli_passes_filled_body(tmp_path, capsys):
    body = tmp_path / "body.md"
    body.write_text(FILLED, encoding="utf-8")
    assert check.main([str(body)]) == 0
    assert "every required section is filled" in capsys.readouterr().out


def test_cli_fails_untouched_template(tmp_path, capsys):
    body = tmp_path / "body.md"
    body.write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    assert check.main([str(body)]) == 1
    assert "pr template:" in capsys.readouterr().err


def test_cli_annotations_mode(tmp_path, capsys):
    body = tmp_path / "body.md"
    body.write_text(FILLED.replace("**Not done:** none", "**Not done:**"), encoding="utf-8")
    assert check.main([str(body), "--annotations"]) == 1
    assert "::error title=PR template::" in capsys.readouterr().out


def test_cli_skips_bot_author(tmp_path, capsys):
    body = tmp_path / "body.md"
    body.write_text("", encoding="utf-8")
    assert check.main([str(body), "--author", "dependabot[bot]"]) == 0
    assert "skipped for bot author" in capsys.readouterr().out


def test_cli_unreadable_body_exits_two(tmp_path, capsys):
    assert check.main([str(tmp_path / "missing.md")]) == 2
    assert "cannot read" in capsys.readouterr().err
