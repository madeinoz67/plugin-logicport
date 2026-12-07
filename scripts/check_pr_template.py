#!/usr/bin/env python3
"""Check a pull request body against .github/PULL_REQUEST_TEMPLATE.md.

The template is the rubric a change is graded against (BP-0153@1.0.0 rule 1).
This check fails a pull request when a required section is empty, so the
template is enforced rather than trusted (BP-0153@1.0.0 rule 8). Each field
it checks is a rule a reviewer would otherwise have to remember.

Usage:
    python scripts/check_pr_template.py BODY_FILE [--author LOGIN] [--annotations]

BODY_FILE holds the pull request body. `--author` is the author's GitHub
login; a login ending in `[bot]` skips the check, because a bot fills the
template in its own way.

Exit codes: 0 pass, 1 the body breaks the rubric, 2 the body could not be read.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REQUIRED_SECTIONS = ("Intent", "Change", "System", "Verification")
DOORS = ("two-way", "one-way")
CLEANUPS = ("none", "needed", "done")
GRADES = ("composes", "extends", "adds")
ISSUE_PATTERN = re.compile(r"#\d+|https://github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+")


def without_comments(text: str) -> str:
    """Return the text outside HTML comments.

    The template's guidance is a comment, not an answer: a section holding
    only guidance is empty.
    """
    out: list[str] = []
    i = 0
    while True:
        start = text.find("<!--", i)
        if start < 0:
            out.append(text[i:])
            return "".join(out)
        out.append(text[i:start])
        end = text.find("-->", start + 4)
        if end < 0:
            return "".join(out)  # an unclosed comment hides the rest
        i = end + 3


def section_text(body: str, name: str) -> str | None:
    """Return a section's text outside comments, or None when it is absent."""
    heading = re.search(rf"^##[ \t]+{re.escape(name)}[ \t]*$", body, re.IGNORECASE | re.MULTILINE)
    if not heading:
        return None
    rest = body[heading.end() :]
    following = re.search(r"^##[ \t]+", rest, re.MULTILINE)
    return without_comments(rest[: following.start()] if following else rest)


def field(text: str, name: str) -> str | None:
    """Return the value of a `**Name:** value` line, or None when absent."""
    match = re.search(rf"^\*\*{re.escape(name)}:\*\*[ \t]*(.*)$", text, re.MULTILINE)
    if not match:
        return None
    return match.group(1).strip().strip("`").strip()


def bullet_field(text: str, name: str) -> str | None:
    """Return the value of a `- Name: value` line, or None when absent."""
    match = re.search(rf"^[-*][ \t]+{re.escape(name)}:[ \t]*(.*)$", text, re.MULTILINE)
    if not match:
        return None
    return match.group(1).strip().strip("`").strip()


def find_problems(body: str) -> list[str]:
    """Return every rubric violation in the body, in section order."""
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    # Strip comments before heading discovery: a heading inside a comment must
    # not make the hidden text after it read as an answer.
    body = without_comments(body)
    problems: list[str] = []
    if not body.strip():
        return ["the pull request body is empty"]

    sections: dict[str, str] = {}
    for name in REQUIRED_SECTIONS:
        text = section_text(body, name)
        if text is None:
            problems.append(f"{name}: section is missing")
            sections[name] = ""
        elif not text.strip():
            problems.append(f"{name}: section is empty")
            sections[name] = text
        else:
            sections[name] = text

    intent = sections["Intent"]
    issue = field(intent, "Issue")
    if not issue:
        problems.append("Intent: **Issue:** must name the tracker issue, for example `Closes #14`")
    elif not ISSUE_PATTERN.search(issue):
        problems.append(f"Intent: **Issue:** must link an issue, not `{issue}`")

    door = field(intent, "Door")
    if door not in DOORS:
        shown = door if door else "nothing"
        problems.append(f"Intent: **Door:** must be `two-way` or `one-way`, not `{shown}`")
    elif door == "one-way" and not field(intent, "What cannot be undone"):
        problems.append("Intent: **What cannot be undone:** is required for a one-way door")

    cleanup = field(intent, "Cleanup")
    if cleanup not in CLEANUPS:
        shown = cleanup if cleanup else "nothing"
        problems.append(f"Intent: **Cleanup:** must be `none`, `needed` or `done`, not `{shown}`")
    elif cleanup == "needed" and not field(intent, "What to delete"):
        problems.append("Intent: **What to delete:** is required when Cleanup is `needed`")

    change = sections["Change"]
    for name in ("Not done", "Decisions made without the requester"):
        if not field(change, name):
            problems.append(f"Change: **{name}:** must say `none` or name the items")

    system = sections["System"]
    if not bullet_field(system, "Blocks"):
        problems.append("System: **Blocks:** must name the building blocks this change touches")
    grade = bullet_field(system, "Grade")
    if grade not in GRADES:
        shown = grade if grade else "nothing"
        problems.append(
            f"System: **Grade:** must be `composes`, `extends` or `adds`, not `{shown}`"
        )

    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check a pull request body against .github/PULL_REQUEST_TEMPLATE.md."
    )
    parser.add_argument("body_file", type=Path, help="file holding the pull request body")
    parser.add_argument(
        "--author", default="", help="pull request author login; a [bot] login skips the check"
    )
    parser.add_argument(
        "--annotations",
        action="store_true",
        help="print GitHub Actions ::error annotations on stdout instead of plain stderr lines",
    )
    args = parser.parse_args(argv)

    if args.author.endswith("[bot]"):
        print(f"pr template: skipped for bot author {args.author}")
        return 0

    try:
        body = args.body_file.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"check_pr_template: cannot read {args.body_file}: {exc}", file=sys.stderr)
        return 2

    problems = find_problems(body)
    if not problems:
        print("pr template: every required section is filled")
        return 0

    for problem in problems:
        if args.annotations:
            print(f"::error title=PR template::{problem}")
        else:
            print(f"pr template: {problem}", file=sys.stderr)
    print(
        "Fill every section of .github/PULL_REQUEST_TEMPLATE.md: "
        "the template is the rubric this change is graded against.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
