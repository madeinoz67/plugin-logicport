#!/usr/bin/env python3
# author: Stephen Eaton
"""The run-owned instance of the verify-logicport harness (ADR 0011).

``launch`` starts this process and nothing else should. It is the host ADR
0011 describes: it builds the pinned SDK's scripted ``MockHost`` from the
fixture ``launch`` sends it, binds the real plugin adapter to it the way the
SDK's own ``PluginSession`` does (open, then the static identify), and serves
control requests over the run directory's Unix socket until ``cleanup`` asks
it to stop.

Fence: the tripwire is armed before anything else is imported, and the
process runs under ``python -I``: no ``PYTHONPATH``, no user site. The
environment that started the operator's command cannot reach in and change
what is bound. The instance starts nothing and signals nothing.

Lifecycle, each step after the one before:

    lock -> socket -> binding -> open -> identify -> ready.json -> serve -> close.json

A failure before ready writes ``instance-failed.json`` and exits 1. Only a
clean stop exits 0.

usage: python -I verify_instance.py --run-id <id>    (the fixture arrives on stdin)
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:  # -I and -P keep the script's directory off sys.path
    sys.path.insert(0, _HERE)

import verify_support  # noqa: E402  (it is the sibling the lines above made importable)
import verify_tripwire  # noqa: E402

REQUEST_TIMEOUT_S = 10.0
#: Endpoints for the tripwire control that cannot name a real device: no
#: vendor is called ``verify-logicport-synthetic``, and the port is a name
#: inside the run directory that nothing creates.
SYNTHETIC_FTDI_URL = "ftdi://verify-logicport-synthetic/254"
SYNTHETIC_SERIAL_PORT = "no-such-device"


class Failed(Exception):
    """The instance could not reach ready: the stage, the refusal and the tripwire state."""

    def __init__(self, stage: str, refusal: str, tripwire: dict[str, Any] | None) -> None:
        super().__init__(f"{stage}: {refusal}")
        self.stage = stage
        self.refusal = refusal
        self.tripwire = tripwire


class Instance:
    """One run's adapter over its scripted host, with the control surface around it."""

    def __init__(self, run: verify_support.Run, fixture_data: bytes, tripwire: Any):
        self.run = run
        self.fixture_data = fixture_data
        self.fixture: verify_support.Fixture | None = None
        self.tripwire = tripwire
        self.state = "starting"
        self.host: Any = None
        self.adapter: Any = None
        self.descriptor: dict[str, Any] = {}
        self.stopped: asyncio.Future[None] | None = None
        self.controlled = False
        self.driven = False
        self.exit_code = 1
        self.busy = asyncio.Lock()

    def tripwire_block(self) -> dict[str, Any] | None:
        """The tripwire state for a record, or ``None`` when it is unknown."""
        try:
            return verify_support.tripwire_report(self.tripwire)
        except verify_tripwire.TripwireUnknown:
            return None

    def context(self, operation_id: str, verb: str | None = None) -> Any:
        """An operation context, with the deadline the descriptor declares for the verb.

        The SDK's own host mints its contexts the same way.
        """
        from benchweave_sdk.testing import MockContext

        operations = self.descriptor.get("operations", {})
        timeouts = [int(policy.get("timeout_ms", 0)) for policy in operations.values()]
        if verb:
            timeout_ms = int(operations[verb]["timeout_ms"])
        else:
            timeout_ms = max(timeouts) if timeouts else 1000
        deadline = self.host.monotonic() + timeout_ms / 1000.0
        return MockContext(operation_id, deadline_monotonic=deadline)


async def start(instance: Instance) -> None:
    """Bind the adapter and reach ready; anything that cannot be proven raises :class:`Failed`."""
    stage = "binding"
    try:
        # The bytes launch hashed: the digest in the manifest and the script are one fixture.
        fixture = verify_support.parse_fixture(instance.fixture_data)
        instance.fixture = fixture
        verify_support.preflight(fixture, instance.tripwire)
        from logicport_plugin.adapter import create_plugin

        host = verify_support.fixture_host_class()(fixture.exchanges)
        adapter = create_plugin()
        instance.host, instance.adapter = host, adapter
        instance.descriptor = verify_support.descriptor()
        stage = "open"
        await adapter.open(instance.descriptor, host, instance.context("verify-open-1"))
        stage = "identify"
        operation_id = "verify-identify-1"
        identify_context = instance.context(operation_id, "identify")
        request = {"operation_id": operation_id, "verb": "identify", "arguments": {}}
        envelope = await adapter.execute(request, identify_context)
        data = envelope.get("data") if envelope.get("status") == "ok" else None
        fields = ("manufacturer", "model", "source")
        declared = instance.descriptor.get("identity", {})
        if (
            not isinstance(data, dict)
            or not all(isinstance(data.get(field), str) for field in fields)
            or data["manufacturer"] != declared.get("manufacturer")
            or data["model"] != declared.get("model")
        ):
            raise verify_support.Refusal("instance_failed", "identify")
        identify = {field: data[field] for field in fields}
        if host.transfers != [] or host.pending != len(fixture.exchanges):
            raise verify_support.Refusal("instance_failed", "identify")
        stage = "tripwire"
        if instance.tripwire.require_armed()["attempts"] != 0:
            raise verify_support.Refusal("instance_failed", "attempts")
    except verify_support.Refusal as refusal:
        raise Failed(stage, refusal.code, instance.tripwire_block()) from None
    except verify_tripwire.TripwireUnknown:
        raise Failed(stage, "tripwire_state_unknown", None) from None
    except Exception:
        raise Failed(stage, "instance_failed", instance.tripwire_block()) from None
    ready = {
        "schema": verify_support.SCHEMA,
        "run_id": instance.run.id,
        "pid": os.getpid(),
        "adapter_opened": True,
        "identify": {"status": "ok", **identify},
        "requests_dispatched": int(identify_context.dispatched),
        "transfers": len(instance.host.transfers),
        "scripted": len(fixture.exchanges),
        "pending": instance.host.pending,
        "tripwire": instance.tripwire_block(),
    }
    try:
        instance.run.write("ready.json", ready)
    except verify_support.Refusal as refusal:
        raise Failed("evidence", refusal.code, instance.tripwire_block()) from None
    instance.state = "ready"


def _attempt(tripwire: Any, boundary: str, call: str, action: Any) -> dict[str, Any]:
    """One synthetic device-open attempt. ``refused`` is true only when the tripwire raised."""
    before = len(tripwire.attempts)
    attempt: dict[str, Any] = {
        "boundary": boundary,
        "call": call,
        "origin": "unknown",
        "refused": False,
    }
    try:
        action()
    except verify_tripwire.DeviceOpenRefused as refused:
        attempt["origin"] = refused.origin
        attempt["refused"] = len(tripwire.attempts) == before + 1
    return attempt


def tripwire_control(instance: Instance) -> dict[str, Any]:
    """The deliberate synthetic device-open attempt, made inside this instance.

    First come the two driver loads that the pinned SDK's openers execute
    before anything else. Loading a driver touches no device (the pyftdi and
    pyusb modules only import and define), so this half is safe even if the
    tripwire were broken. Only when the tripwire has just refused both does
    the control call the SDK's own device-open functions, with endpoints that
    cannot name a real device. An attempt the tripwire does not refuse ends
    the control: the second half is never reached.
    """
    import importlib

    def load(module: str) -> None:
        importlib.import_module(module)

    tripwire = instance.tripwire
    attempts = [
        _attempt(tripwire, "pyftdi", "import", lambda: load("pyftdi.ftdi")),
        _attempt(tripwire, "serial", "import", lambda: load("serial")),
    ]
    if all(attempt["refused"] for attempt in attempts) and instance.tripwire_block() is not None:
        from benchweave_sdk_server import ftdi, serial

        endpoint = str(instance.run.dir / SYNTHETIC_SERIAL_PORT)
        attempts += [
            _attempt(tripwire, "pyftdi", "open_ftdi", lambda: ftdi.open_ftdi(SYNTHETIC_FTDI_URL)),
            _attempt(
                tripwire,
                "serial",
                "open_serial_port",
                lambda: serial.open_serial_port(endpoint, {}),
            ),
        ]
    refused = sum(attempt["refused"] for attempt in attempts)
    return {
        "schema": verify_support.SCHEMA,
        "run_id": instance.run.id,
        "status": "caught" if refused == len(attempts) == 4 else "not_caught",
        "attempted": len(attempts),
        "refused": refused,
        "reached_driver": len(attempts) - refused,
        "attempts": attempts,
        "recorded_at": verify_support.now(),
        "tripwire": instance.tripwire_block(),
    }


async def capture(instance: Instance, op: str) -> dict[str, Any]:
    """Drive the capture feature once: the fixture's request through the real adapter.

    The capture passes only when the adapter answers the fixture's expected
    result and consumes the script exactly. The mock's own exception on an
    unexpected transfer is a capture failure like any other.
    """
    if instance.driven:
        return {"op": op, "refusal": "capture_already_driven"}
    instance.driven = True
    fixture, host = instance.fixture, instance.host
    request = json.loads(json.dumps(fixture.request))
    context = instance.context(request["operation_id"], request["verb"])
    before = len(host.transfers)
    try:
        envelope = await instance.adapter.execute(request, context)
    except Exception:
        envelope = {}
    data = envelope.get("data") if envelope.get("status") == "ok" else None
    result = data.get("result") if isinstance(data, dict) else None
    matched = isinstance(result, dict) and result == fixture.expected["result"]
    transfers, pending = len(host.transfers) - before, host.pending
    refusal = None
    if not matched:
        refusal = "capture_mismatch" if isinstance(result, dict) else "capture_failed"
    elif transfers != len(fixture.exchanges) or pending != 0:
        refusal = "exchanges_not_consumed"
    tripwire = instance.tripwire_block()
    if tripwire is None:
        refusal = "tripwire_state_unknown"
    kinds: dict[str, int] = {}
    for entry in host.evidence:
        kinds[str(entry.get("kind"))] = kinds.get(str(entry.get("kind")), 0) + 1
    keep = not set(verify_support.CAPTURE_RESULT_KEYS) - set(result or {})
    record = {
        "schema": verify_support.SCHEMA,
        "run_id": instance.run.id,
        "feature": "capture",
        "action": "read_samples",
        "status": "failed" if refusal else "captured",
        "refusal": refusal,
        "fixture": {"name": fixture.name, "sha256": fixture.sha256},
        "result": verify_support.capture_summary(result) if keep else None,
        "matches_expected": matched,
        "scripted": len(fixture.exchanges),
        "transfers": transfers,
        "pending": pending,
        "evidence": [{"kind": kind, "count": kinds[kind]} for kind in sorted(kinds)],
        "recorded_at": verify_support.now(),
        "tripwire": tripwire,
    }
    instance.run.write("capture.json", record)
    return {"op": op, "status": record["status"], "refusal": refusal}


async def stop(instance: Instance, reason: str = "stop") -> dict[str, Any]:
    """Close the adapter as the SDK host does and record it; the reply is sent before the exit."""
    record = {
        "schema": verify_support.SCHEMA,
        "run_id": instance.run.id,
        "status": "failed",
        "reason": reason,
        "adapter_closed": False,
        "transport_closed": False,
        "recorded_at": verify_support.now(),
        "tripwire": None,
    }
    instance.state = "closing"
    try:
        await instance.adapter.close(instance.context("verify-close-1"))
        record["adapter_closed"] = True
        record["transport_closed"] = instance.host.closed is True
        record["tripwire"] = instance.tripwire_block()
        clean = reason == "stop" and record["transport_closed"] and record["tripwire"] is not None
        if clean:
            record["status"] = "closed"
            instance.exit_code = 0
    except Exception:
        pass
    try:
        instance.run.write("close.json", record)
    except verify_support.Refusal:
        instance.exit_code = 1
    return {"op": "stop", "status": record["status"]}


async def control(instance: Instance, op: str) -> dict[str, Any]:
    """Run the tripwire control once. A tripwire that does not catch ends the instance."""
    if instance.controlled:
        return {"op": op, "refusal": "tripwire_control_already_run"}
    instance.controlled = True
    record = tripwire_control(instance)
    instance.run.write("tripwire-control.json", record)
    if record["status"] != "caught":
        # The state is unknown now: stop serving, close, and leave a failed close record.
        await stop(instance, "tripwire_control_failed")
    return {"op": op, "status": record["status"]}


async def dispatch(instance: Instance, request: Any) -> dict[str, Any]:
    op = request.get("op") if isinstance(request, dict) else None
    if instance.state != "ready" or instance.stopped is None:
        return {"op": op, "refusal": "instance_not_running"}
    if op == "identify":
        return {"op": "identify", "pid": os.getpid(), "run_id": instance.run.id, "state": "ready"}
    if op == "stop":
        async with instance.busy:
            return await stop(instance)
    if op == "tripwire-control":
        async with instance.busy:
            return await control(instance, op)
    if op == "drive":
        async with instance.busy:
            return await capture(instance, op)
    return {"op": op, "refusal": "instance_request_unknown"}


async def handle(instance: Instance, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    """One control connection: one request line in, one reply line out."""
    op = None
    try:
        line = await asyncio.wait_for(reader.readline(), REQUEST_TIMEOUT_S)
        request = json.loads(line) if line else None
        op = request.get("op") if isinstance(request, dict) else None
        reply = await dispatch(instance, request)
    except Exception:
        reply = {"op": op, "refusal": "instance_request_failed"}
    try:
        writer.write(json.dumps(reply).encode() + b"\n")
        await asyncio.wait_for(writer.drain(), REQUEST_TIMEOUT_S)
    except Exception:
        pass
    writer.close()
    if instance.state == "closing" and instance.stopped is not None and not instance.stopped.done():
        instance.stopped.set_result(None)


async def serve(run: verify_support.Run, fixture_data: bytes, tripwire: Any) -> int:
    socket_path = run.dir / verify_support.CONTROL_SOCKET
    socket_path.unlink(missing_ok=True)
    instance = Instance(run, fixture_data, tripwire)
    server = await asyncio.start_unix_server(
        lambda reader, writer: handle(instance, reader, writer), path=str(socket_path)
    )
    try:
        await start(instance)
    except Failed as failed:
        server.close()
        socket_path.unlink(missing_ok=True)
        try:
            run.write(
                "instance-failed.json",
                {
                    "schema": verify_support.SCHEMA,
                    "run_id": run.id,
                    "stage": failed.stage,
                    "refusal": failed.refusal,
                    "recorded_at": verify_support.now(),
                    "tripwire": failed.tripwire,
                },
            )
        except verify_support.Refusal:
            pass
        return 1
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    instance.stopped = stopped
    await stopped
    server.close()
    socket_path.unlink(missing_ok=True)
    return instance.exit_code


def main() -> int:
    parser = argparse.ArgumentParser(prog="verify_instance.py", allow_abbrev=False)
    parser.add_argument("--run-id", required=True)
    run_id = parser.parse_args().run_id
    os.umask(0o077)
    # launch records this process in the manifest before it sends the fixture, so
    # the fixture line is also the signal that the manifest names us.
    fixture_line = sys.stdin.readline()
    try:
        run = verify_support.open_run(run_id)
        child = run.manifest["child"]
        if child is None or child["pid"] != os.getpid():
            return 1
        tripwire = verify_tripwire.install()
    except (verify_support.Refusal, verify_tripwire.TripwireUnknown):
        return 1
    lock_fd = os.open(run.dir / verify_support.INSTANCE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        run.write(
            "instance-failed.json",
            {
                "schema": verify_support.SCHEMA,
                "run_id": run.id,
                "stage": "lock",
                "refusal": "instance_lock_held",
                "recorded_at": verify_support.now(),
                "tripwire": verify_support.tripwire_report(tripwire),
            },
        )
        return 1
    # lock_fd stays open for the life of the process: the kernel releases the lock at exit.
    try:
        fixture_text = json.loads(fixture_line)["fixture"]
    except (ValueError, KeyError, TypeError):
        fixture_text = None  # an unusable fixture fails inside the instance, on record
    data = fixture_text.encode("utf-8", "surrogateescape") if isinstance(fixture_text, str) else b""
    return asyncio.run(serve(run, data, tripwire))


if __name__ == "__main__":
    sys.exit(main())
