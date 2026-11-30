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
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, NoReturn

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:  # -I and -P keep the script's directory off sys.path
    sys.path.insert(0, _HERE)

import verify_support  # noqa: E402  (it is the sibling the lines above made importable)
import verify_tripwire  # noqa: E402

READY_TIMEOUT_S = 30.0
IDENTIFY_TIMEOUT_S = 5.0
STOP_TIMEOUT_S = 10.0
EXIT_TIMEOUT_S = 5.0
CONTROL_TIMEOUT_S = 30.0
DRIVE_TIMEOUT_S = 65.0

EPILOG = """\
exit codes: 0 passed, 1 refused or failed, 2 usage error
a failed command prints nothing to stdout; with --json its report goes to stderr
reads:   pyproject.toml, src/logicport_plugin/adapter.py, src/logicport_plugin/descriptor.json,
         the fixture and the skill's own files under .claude/skills/verify-logicport/
writes:  .verify/<run-id>/ only; the report's "files" names each file read and written
network: none   external services: none
docs: docs/adr/0011-verify-logicport.md
support: https://github.com/madeinoz67/plugin-logicport/issues
"""
FIXTURE_HELP = (
    "the capture fixture: a JSON file, or - for stdin (default: the skill's own)"
)
RUN_ID_HELP = "the run's id: 8 to 64 lowercase letters, digits or dashes"


class _Parser(argparse.ArgumentParser):
    """Suggest the near-miss command and run nothing."""

    def error(self, message: str) -> NoReturn:
        if "unknown parser" in message or "invalid choice" in message:
            near = difflib.get_close_matches(message.split("'")[1], COMMANDS, n=1)
            if near:
                message = f"{message}; did you mean '{near[0]}'? nothing was run"
        super().error(message)


def _command(commands: Any, name: str, help: str, description: str) -> argparse.ArgumentParser:
    return commands.add_parser(
        name,
        help=help,
        description=description,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )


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
    doctor = _command(
        commands,
        "doctor",
        "read-only: is a verification run safe to drive in this checkout?",
        "Check fixture availability and the fixture-only binding, and report that no"
        " real-device binding is active. Dispatches no request and writes nothing.",
    )
    doctor.add_argument(
        "--fixture", default=str(verify_support.DEFAULT_FIXTURE), metavar="FILE", help=FIXTURE_HELP
    )
    launch = _command(
        commands,
        "launch",
        "start the run-owned instance: adapter open, then the static identify",
        "Create the run directory .verify/<run-id>/ (mode 0700), start one instance process and"
        " report ready only after the adapter opened and the static identify answered against"
        " the mock. A missing fixture, a live host or an unknown tripwire state starts nothing.",
    )
    launch.add_argument("--run-id", metavar="ID", help=RUN_ID_HELP + " (default: minted)")
    launch.add_argument(
        "--fixture", default=str(verify_support.DEFAULT_FIXTURE), metavar="FILE", help=FIXTURE_HELP
    )
    drive = _command(
        commands,
        "drive",
        "drive the capture feature through the run's instance and record the proof",
        "Send the fixture's capture request to the run's instance. The capture passes only when"
        " the adapter answers the fixture's expected result and consumes the script exactly."
        " The instance must be serving; each feature is driven once per run.",
    )
    drive.add_argument("--run-id", required=True, metavar="ID", help=RUN_ID_HELP)
    drive.add_argument(
        "--feature", required=True, choices=["capture"], help="which feature to drive"
    )
    control = _command(
        commands,
        "tripwire-control",
        "make one deliberate synthetic device-open attempt inside the run's instance",
        "Prove the tripwire. The run's instance tries to load the device drivers and, when both"
        " loads are refused, calls the pinned SDK's own device-open functions with synthetic"
        " endpoints. Every attempt must be refused and counted before any access. The instance"
        " must be serving; the control runs once per run.",
    )
    control.add_argument("--run-id", required=True, metavar="ID", help=RUN_ID_HELP)
    cleanup = _command(
        commands,
        "cleanup",
        "close the adapter, stop the run-owned instance and keep the evidence",
        "Verify that the run is yours and that its instance is the one the manifest names,"
        " ask it to close the adapter and exit, verify the exit, and verify that the evidence"
        " survives. Cleanup never signals: an ownership it cannot verify refuses and deletes"
        " nothing.",
    )
    cleanup.add_argument("--run-id", required=True, metavar="ID", help=RUN_ID_HELP)
    return parser


def _run_files(run: verify_support.Run, *names: str) -> list[str]:
    return [f"{verify_support.EVIDENCE_ROOT}/{run.id}/{name}" for name in names]


def _report(
    run: verify_support.Run,
    record: dict[str, Any],
    writes: list[str],
    fixture: str | None = None,
) -> dict[str, Any]:
    """A command's stdout report: its evidence record, plus where the evidence is."""
    attempts = record["run"]["attempts"] if "run" in record else record["tripwire"]["attempts"]
    reads = [*verify_support.READ_FILES, *([verify_support.relative(fixture)] if fixture else [])]
    return {
        **record,
        "evidence_dir": f"{verify_support.EVIDENCE_ROOT}/{run.id}",
        "device_open_attempts": attempts,
        "files": {"reads": reads, "writes": _run_files(run, *writes)},
    }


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
        "files": {
            "reads": [*verify_support.READ_FILES, verify_support.relative(args.fixture)],
            "writes": [],
        },
        **checks,
    }


def _launch_record(
    run: verify_support.Run,
    doctor: dict[str, Any] | None,
    identify: dict[str, Any] | None,
    child: dict[str, Any] | None,
    refusal: str | None,
    tripwire: Any,
) -> dict[str, Any]:
    return {
        "schema": verify_support.SCHEMA,
        "run_id": run.id,
        "command": "launch",
        "status": "failed" if refusal else "ready",
        "refusal": refusal,
        "child_started": child is not None,
        "recorded_at": verify_support.now(),
        "doctor": doctor,
        "identify": identify,
        "child": child,
        "tripwire": verify_support.tripwire_report(tripwire),
    }


def _start_instance(
    run: verify_support.Run, fixture: verify_support.Fixture, tripwire: Any, started: dict[str, Any]
) -> dict[str, Any]:
    """Start the run-owned instance and wait for ready; a failure stops it and refuses.

    ``started["child"]`` holds the child's identity as soon as the process
    exists, so a caller that refuses can still report what it started.
    """
    process = subprocess.Popen(
        [sys.executable, "-I", str(verify_support.INSTANCE), "--run-id", run.id],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(verify_support.repo_root()),
        start_new_session=True,
    )
    child = {
        "pid": process.pid,
        "ppid": os.getpid(),
        "started_at": verify_support.now(),
        "state": "starting",
        "instance_sha256": verify_support.file_digest(verify_support.INSTANCE),
    }
    started["child"] = child
    run.manifest["child"] = child
    run.write(verify_support.MANIFEST, run.manifest)
    try:
        parameters = json.dumps({"schema": verify_support.SCHEMA, "fixture": fixture.text})
        try:
            process.stdin.write(parameters.encode() + b"\n")
            process.stdin.close()
        except OSError:  # the instance already left; the loop below reports why
            pass
        deadline = time.monotonic() + READY_TIMEOUT_S
        while not (run.dir / "ready.json").exists():
            if process.poll() is not None:
                failed = run.dir / "instance-failed.json"
                stage = run.read("instance-failed.json") if failed.exists() else {}
                refusal = stage.get("refusal", "instance_failed")
                raise verify_support.Refusal(refusal, stage.get("stage"))
            if time.monotonic() > deadline:
                raise verify_support.Refusal("instance_start_timeout")
            time.sleep(0.01)
        ready = run.read("ready.json")
        try:
            answer = verify_support.identify(run, IDENTIFY_TIMEOUT_S)
        except verify_support.Unreachable:
            raise verify_support.Refusal("instance_unresponsive") from None
        if (
            ready["pid"] != process.pid
            or answer.get("pid") != process.pid
            or answer.get("run_id") != run.id
        ):
            raise verify_support.Refusal("instance_identity_mismatch")
    except verify_support.Refusal:
        # This process is our own child, so stopping it needs no attribution.
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=EXIT_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        child["state"] = "failed"
        run.write(verify_support.MANIFEST, run.manifest)
        raise
    child["state"] = "ready"
    run.write(verify_support.MANIFEST, run.manifest)
    return ready


def command_launch(args: argparse.Namespace, tripwire: Any) -> dict[str, Any]:
    """A launch that refuses anywhere still reports whether it started a child."""
    started: dict[str, Any] = {"child": None}
    try:
        return _launch(args, tripwire, started)
    except verify_support.Refusal as refusal:
        refusal.extra.setdefault("child_started", started["child"] is not None)
        raise


def _launch(args: argparse.Namespace, tripwire: Any, started: dict[str, Any]) -> dict[str, Any]:
    fixture = verify_support.load_fixture(args.fixture)
    run = verify_support.create_run(args.run_id or verify_support.mint_run_id(), fixture)
    doctor = None
    try:
        # launch.json carries its own tripwire block; the doctor block is the rest of preflight.
        doctor = {
            key: value
            for key, value in verify_support.preflight(fixture, tripwire).items()
            if key != "tripwire"
        }
        ready = _start_instance(run, fixture, tripwire, started)
    except verify_support.Refusal as refusal:
        child = started["child"]
        run.write("launch.json", _launch_record(run, doctor, None, child, refusal.code, tripwire))
        raise
    identify = ready["identify"]
    run.write(
        "launch.json", _launch_record(run, doctor, identify, started["child"], None, tripwire)
    )
    return _report(
        run,
        run.read("launch.json"),
        ["manifest.json", "launch.json", "ready.json"],
        args.fixture,
    )


def _unharmed(pid: int | None) -> dict[str, Any]:
    """For a refusal: the child as it was found, so the report says what was left alone."""
    return {"child": None if pid is None else {"pid": pid, "exited": False, "stop": "none"}}


def _instance_identity(run: verify_support.Run) -> tuple[int | None, bool]:
    """The manifest's child pid, and whether a process holds the run's instance lock.

    A lock holder must be the instance the manifest names: it answers
    ``identify`` with that pid. A holder that answers with another pid, or
    that does not answer, is refused before anything is written or asked.
    """
    child = run.manifest["child"]
    pid = child["pid"] if child else None
    if not verify_support.lock_held(run.dir):
        return pid, False
    unharmed = _unharmed(pid)
    if pid is None or child["state"] == "failed":
        raise verify_support.Refusal("ownership_unverifiable", extra=unharmed)
    try:
        answer = verify_support.identify(run, IDENTIFY_TIMEOUT_S)
    except verify_support.Unreachable:
        raise verify_support.Refusal("instance_unresponsive", f"pid {pid}", unharmed) from None
    if answer.get("pid") != pid or answer.get("run_id") != run.id:
        raise verify_support.Refusal("ownership_mismatch", f"pid {pid} answering", unharmed)
    return pid, True


def _require_serving(run: verify_support.Run) -> None:
    pid, held = _instance_identity(run)
    if not held:
        raise verify_support.Refusal("instance_not_running", extra=_unharmed(pid))


def _ask(run: verify_support.Run, op: str, timeout: float) -> dict[str, Any]:
    """One request to the run's serving instance; a holder that stops answering refuses."""
    try:
        return verify_support.control_request(run, {"op": op}, timeout)
    except verify_support.Unreachable:
        child = run.manifest["child"]
        pid = child["pid"] if child else None
        raise verify_support.Refusal(
            "instance_unresponsive", f"pid {pid}", _unharmed(pid)
        ) from None


def _require_ran(reply: dict[str, Any], seen: dict[str, Any]) -> None:
    """Refuse when the instance declined the request itself, so nothing ran."""
    if "status" not in reply:
        code = str(reply.get("refusal", "instance_request_failed"))
        raise verify_support.Refusal(code, extra=seen)


def command_tripwire_control(args: argparse.Namespace, tripwire: Any) -> dict[str, Any]:
    """Make the deliberate synthetic device-open attempt inside the run's own instance."""
    run = verify_support.open_run(args.run_id)
    _require_serving(run)
    reply = _ask(run, "tripwire-control", CONTROL_TIMEOUT_S)
    seen = {"device_open_attempts": verify_support.attempts_seen(run)}
    _require_ran(reply, seen)
    record = run.read("tripwire-control.json")
    if record["status"] != "caught":
        raise verify_support.Refusal("tripwire_not_caught", extra=seen)
    return _report(run, record, ["tripwire-control.json"])


def command_drive(args: argparse.Namespace, tripwire: Any) -> dict[str, Any]:
    """Drive one mapped feature of the run's instance and record the command's status."""
    run = verify_support.open_run(args.run_id)
    _require_serving(run)
    reply = _ask(run, "drive", DRIVE_TIMEOUT_S)
    seen = {"device_open_attempts": verify_support.attempts_seen(run)}
    _require_ran(reply, seen)
    record = run.read("capture.json")
    run.write(
        "drive.json",
        {
            "schema": verify_support.SCHEMA,
            "run_id": run.id,
            "command": "drive",
            "feature": "capture",
            "status": record["status"],
            "refusal": record["refusal"],
            "recorded_at": verify_support.now(),
            "tripwire": verify_support.tripwire_report(tripwire),
        },
    )
    if record["status"] != "captured":
        raise verify_support.Refusal(str(record["refusal"]), extra={**seen, "capture": record})
    return _report(run, record, ["capture.json", "drive.json"])


def command_cleanup(args: argparse.Namespace, tripwire: Any) -> dict[str, Any]:
    run = verify_support.open_run(args.run_id)
    pid, held = _instance_identity(run)
    unharmed = _unharmed(pid)
    before = run.evidence()
    stop = "request" if held else ("already_exited" if pid is not None else "none")
    if held:
        _ask(run, "stop", STOP_TIMEOUT_S)
    if pid is not None:
        deadline = time.monotonic() + EXIT_TIMEOUT_S
        while verify_support.lock_held(run.dir) and time.monotonic() < deadline:
            time.sleep(0.02)
        if verify_support.lock_held(run.dir) or not verify_support.process_gone(
            pid, EXIT_TIMEOUT_S
        ):
            raise verify_support.Refusal("instance_still_present", f"pid {pid}", unharmed)
    after = run.evidence()
    refusal = None
    try:
        attempts = verify_support.tripwire_verdict(run)
        state = "armed"
    except verify_support.Refusal:
        attempts, state = verify_support.attempts_seen(run), "unknown"
        refusal = "tripwire_state_unknown"
    child = run.manifest["child"]
    reached_ready = child is not None and child["state"] == "ready"
    intact = all(after.get(name) == digest for name, digest in before.items())
    survived = intact and (not reached_ready or "close.json" in after)
    if refusal is None and not survived:
        refusal = "evidence_invalid"
    record = {
        "schema": verify_support.SCHEMA,
        "run_id": run.id,
        "command": "cleanup",
        "status": "failed" if refusal else "cleaned",
        "refusal": refusal,
        "recorded_at": verify_support.now(),
        "ownership": "verified",
        "child": None if pid is None else {"pid": pid, "exited": True, "stop": stop},
        "evidence": {"survived": survived, "records": sorted(after)},
        "run": {"tripwire": state, "attempts": attempts},
        "tripwire": verify_support.tripwire_report(tripwire),
    }
    run.write("cleanup.json", record)
    if refusal:
        extra = {"child": record["child"], "evidence": record["evidence"], "run": record["run"]}
        raise verify_support.Refusal(refusal, extra=extra)
    return _report(run, record, ["cleanup.json"])


COMMANDS = {
    "doctor": command_doctor,
    "launch": command_launch,
    "drive": command_drive,
    "tripwire-control": command_tripwire_control,
    "cleanup": command_cleanup,
}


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
    skill = {"name": verify_support.SKILL_NAME, "version": verify_support.SKILL_VERSION}
    report = {
        "schema": verify_support.SCHEMA,
        "command": args.command,
        "status": "failed",
        "refusal": failure.code,
        "detail": failure.detail,
        "fix": verify_support.REFUSAL_FIXES.get(failure.code, ""),
        "exit": 1,
        "skill": skill,
        **failure.extra,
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
            f"{skill['name']} {skill['version']}: {args.command} refused: {failure.code}"
            f"{f' ({failure.detail})' if failure.detail is not None else ''}\n"
        )
        sys.stderr.write(f"fix: {report['fix']}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
