#!/usr/bin/env python3
# author: Stephen Eaton
"""The verify-logicport entry point (ADR 0011): a fixture-only adapter runner.

The harness proves capture through the real plugin adapter with the pinned
SDK's scripted ``MockHost``. It builds that host itself and offers no option,
environment variable or config key that selects a transport provider or a
device. The LogicPort stays outside the verification path: a tripwire at the
device-open boundary refuses every driver load (see ``verify_tripwire.py``).

Commands: ``doctor`` (read-only), ``launch``, ``drive``, ``tripwire-control``
and ``cleanup``. Exit codes: 0 passed, 1 refused or failed, 2 usage error.
A failed command prints nothing to stdout; its report goes to stderr.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
import traceback
from pathlib import Path
from typing import Any, NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parent))

import verify_support  # noqa: E402  (the script directory is not on sys.path under -I or -P)
import verify_tripwire  # noqa: E402

EPILOG = """\
exit codes: 0 passed, 1 refused or failed, 2 usage error
a failed command prints nothing to stdout; with --json its report goes to stderr
network: none   external services: none
docs: docs/adr/0011-verify-logicport.md
support: https://github.com/madeinoz67/plugin-logicport/issues
"""


class _Parser(argparse.ArgumentParser):
    """Suggest the near-miss command and run nothing."""

    def error(self, message: str) -> NoReturn:
        if "unknown parser" in message or "invalid choice" in message:
            near = difflib.get_close_matches(message.split("'")[1], COMMANDS, n=1)
            if near:
                message = f"{message}; did you mean '{near[0]}'? nothing was run"
        super().error(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="verify_logicport.py",
        description=(
            "Prove the LogicPort plugin's capture against a scripted fixture. Never a device."
        ),
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--json", action="store_true", help="print the report as one JSON object")
    parser.add_argument(
        "--verbose", action="store_true", help="print the traceback of an internal error"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser(
        "doctor",
        help="read-only: is a verification run safe to drive in this checkout?",
        description=(
            "Check fixture availability and the fixture-only binding, and report that no"
            " real-device binding is active. Dispatches no request and writes nothing."
        ),
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    doctor.add_argument(
        "--fixture",
        default=str(verify_support.DEFAULT_FIXTURE),
        metavar="FILE",
        help="the capture fixture to check: a JSON file, or - for stdin (default: the skill's own)",
    )
    return parser


def _files(reads: list[str], writes: list[str]) -> dict[str, list[str]]:
    return {"reads": reads, "writes": writes}


def command_doctor(args: argparse.Namespace, tripwire: Any) -> dict[str, Any]:
    fixture = verify_support.load_fixture(args.fixture)
    checks = verify_support.preflight(fixture, tripwire)
    return {
        "schema": verify_support.SCHEMA,
        "command": "doctor",
        "status": "passed",
        "refusal": None,
        "exit": 0,
        "skill": {"name": verify_support.SKILL_NAME, "version": verify_support.SKILL_VERSION},
        "files": _files(["pyproject.toml", args.fixture, "src/logicport_plugin/adapter.py",
                         "src/logicport_plugin/descriptor.json"], []),
        **checks,
    }


COMMANDS = {"doctor": command_doctor}


def _plain(report: dict[str, Any]) -> str:
    """One ``key: value`` line per leaf, so a reader can grep the report."""
    lines: list[str] = []

    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}" if path else key)
        else:
            lines.append(f"{path}: {json.dumps(value)}")

    walk(report, "")
    return "\n".join(lines) + "\n"


def _emit(stream: Any, report: dict[str, Any], as_json: bool) -> None:
    stream.write(json.dumps(report, indent=2) + "\n" if as_json else _plain(report))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    tripwire: Any = None
    try:
        tripwire = verify_tripwire.install()
        report = COMMANDS[args.command](args, tripwire)
    except verify_support.Refusal as refusal:
        failure = refusal
    except verify_tripwire.TripwireUnknown as unknown:
        failure = verify_support.Refusal("tripwire_state_unknown", unknown.reason)
    except Exception as error:  # a bug in the harness: name it, never a traceback by default
        if args.verbose:
            traceback.print_exc()
        failure = verify_support.Refusal("internal_error", type(error).__name__)
    else:
        _emit(sys.stdout, report, args.json)
        return 0
    state = (
        tripwire.state()
        if tripwire is not None
        else {"state": "unknown", "attempts": 0, "reason": failure.detail}
    )
    report = {
        "schema": verify_support.SCHEMA,
        "command": args.command,
        "status": "failed",
        "refusal": failure.code,
        "detail": failure.detail,
        "fix": verify_support.REFUSAL_FIXES.get(failure.code, ""),
        "exit": 1,
        "tripwire": {
            "state": state["state"],
            "attempts": state["attempts"],
            "reason": state["reason"],
            "guarded": list(verify_tripwire.GUARDED_ROOTS),
        },
    }
    if args.json:
        _emit(sys.stderr, report, True)
    else:
        sys.stderr.write(
            f"verify-logicport: {args.command} refused: {failure.code}"
            f"{f' ({failure.detail})' if failure.detail is not None else ''}\n"
        )
        sys.stderr.write(f"fix: {report['fix']}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
