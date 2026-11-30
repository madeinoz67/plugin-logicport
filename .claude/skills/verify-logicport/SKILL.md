---
name: verify-logicport
description: Prove the LogicPort plugin's capture through the real plugin adapter against a scripted fixture, never against a device. Use when a change under src/logicport_plugin needs behaviour proof for QA (capture, adapter lifecycle, descriptor or plugin UI), before a pull request, or to answer "does the capture still work?" without hardware.
---

# verify-logicport

**The LogicPort is real hardware. This skill never touches it.** The proof runs the real plugin adapter over the pinned SDK's scripted `MockHost`, as [ADR 0011](../../../docs/adr/0011-verify-logicport.md) decides. A tripwire at the device-open boundary refuses every device driver load, and a check that cannot prove what the ADR asks fails.

The suite in `tests/` proves the internals. This skill proves one path a QA lane can repeat: launch, drive the capture, clean up, keep the evidence.

## The fence

1. MUST run every check through the entry point below. It builds the mock host itself. No option, environment variable or config key selects a transport provider or a device.
2. MUST NOT start the standalone host on a live transport: `benchweave-sdk-server serve --transport serial` or `ftdi`, `--device`, or a binding document. MUST NOT plug, unplug or configure anything.
3. MUST NOT import `pyftdi`, `serial` or `usb`, list ports, or look whether a device is attached.
4. MUST NOT edit `src/logicport_plugin/` or the SDK pin to make a run pass. A refusal is the skill working: read the code, fix the cause in the change under test, run again.
5. MUST report a refusal as a refusal. Only `status: "captured"` followed by `status: "cleaned"` is proof.

## Launch

From the root of the checkout under test, once per checkout. Both extras: the skill needs `test`, and the two gates need `lint`:

```sh
uv sync --extra test --extra lint
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py doctor
```

Then start one run. `launch` mints the run id and prints it as `run_id: "…"`:

```sh
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py launch
```

To choose the id, add `--run-id <id>`: 8 to 64 lowercase letters, digits or dashes. To use another capture fixture, add `--fixture <file>`, or `--fixture -` for stdin.

`launch` creates `.verify/<run-id>/` with mode `0700`, starts one instance process, and reports ready only after the adapter opened and the static `identify` answered against the mock. Ready means all of these:

- The exit code is 0 and the report shows `status: "ready"`.
- `.verify/<run-id>/ready.json` shows `adapter_opened: true`, an `identify` of Intronix and LogicPort, `transfers: 0` and `tripwire.attempts: 0`.
- `.verify/<run-id>/manifest.json` holds your uid under `owner` and the instance's pid under `child`.

The instance is the only process a run starts. It serves until `cleanup` stops it, so run Cleanup after every run, including a failed one.

## Doctor

Run it first, and again whenever a result looks wrong. It is read-only: it dispatches no request and writes nothing.

```sh
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py doctor
```

Exit 0 with `status: "passed"` means a run is safe to drive here. Read these lines:

- `binding.real_device_active: false` and `binding.host: "benchweave_sdk.testing.MockHost"`: the only binding is the fixture host the entry point built, proven to be the pinned SDK's own class.
- `tripwire.state: "armed"` and `tripwire.attempts: 0`.
- `sdk.pinned` equal to `sdk.installed`.
- `control_socket.headroom_bytes`: the longest run id that fits here.

Doctor does not answer for a host's binding document (a `device-bindings.json`, or `BENCHWEAVE_STANDALONE_BINDINGS`). This skill reads neither, and a run never consults them.

## Drive

Drive the capture feature of a ready run:

```sh
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py drive --run-id <run-id> --feature capture
```

Expected end state:

- Exit 0, `status: "captured"`, `device_open_attempts: 0`.
- `.verify/<run-id>/capture.json` shows `matches_expected: true`, `transfers` equal to `scripted`, `pending: 0`, and the fixture's name and digest under `fixture`.

The capture passes only when the adapter answers the fixture's expected result and consumes the script exactly. Three refusals show that those checks are live. Each needs its own run, because the fixture is fixed at launch:

- a script one exchange short refuses `capture_failed`;
- a script one exchange long refuses `exchanges_not_consumed`;
- another expected result refuses `capture_mismatch`.

`capture` is the only feature the entry point drives. The other three feature pages carry their own offline commands.

To prove the tripwire, in its own run or before the capture:

```sh
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py tripwire-control --run-id <run-id>
```

Exit 0 with `status: "caught"`. `.verify/<run-id>/tripwire-control.json` lists four attempts, each `refused: true`, and names the function the tripwire stopped. The last two are the pinned SDK's own device-open functions, called with synthetic endpoints. `cleanup` then reports `run.attempts: 4`. A run without the control reports `run.attempts: 0`.

## Evidence

Every run writes to `<checkout>/.verify/<run-id>/`. Git ignores it. The directory is mode `0700` and every record is `0600`, whatever the umask.

| File | Written by | Holds |
| --- | --- | --- |
| `manifest.json` | launch | the owner's uid, the fixture identity, the child's pid and state |
| `launch.json` | launch | the doctor checks, the identify answer, the child, `child_started` |
| `ready.json` | the instance | `adapter_opened`, the identify answer, the transfer counts |
| `tripwire-control.json` | the instance | each synthetic attempt and where it was refused |
| `capture.json` | the instance | the fixture identity, the result's integers, the exchange counts |
| `drive.json` | drive | the command's status |
| `close.json` | the instance | `adapter_closed`, `transport_closed`, the final tripwire state |
| `instance-failed.json` | the instance | the stage and the refusal of an instance that could not start |
| `cleanup.json` | cleanup | the child's exit, the records kept, the run's tripwire verdict |

`instance.lock` and `ctl` are run state, not evidence: the lock proves that the instance is alive, and `ctl` is its control socket.

Proof standards:

- `EVIDENCE_FIELDS` in `.claude/skills/verify-logicport/helpers/verify_support.py` is the field allowlist. A record with another field is refused before it is written. Every value is a number, a flag, an enumeration, a digest, a time stamp or a slug. No environment value and no local path is written.
- The records hold the action and the resulting state: `capture.json` keeps the exchange counts as well as the result.
- Say what a run does not prove. The fixture is synthetic and scripted. It proves the exchange logic and the decode through the adapter, not device timing, the FPGA load or any hardware behaviour.
- Keep `.verify/` local. Do not paste a run directory into an issue.

## Cleanup

```sh
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py cleanup --run-id <run-id>
/bin/ls -la .verify/<run-id>/
```

Exit 0 with `status: "cleaned"` means:

- `child.exited: true` and `child.stop: "request"`: the instance closed the adapter and left. `close.json` shows `adapter_closed: true` and `transport_closed: true`.
- `evidence.survived: true`: every record written before the cleanup is still there, unchanged.
- `run.tripwire: "armed"`, and `run.attempts` is 0, or 4 for a run with the control.

Cleanup acts only on a run it can attribute, and it never signals:

- The manifest must name the run and your uid, the directory must be mode `0700`, and the process holding the lock must answer with the manifest's pid. A mismatch refuses with `ownership_mismatch`. Anything cleanup cannot verify refuses with `ownership_unverifiable`. Both leave every file and the instance as they were.
- An instance that does not answer refuses with `instance_unresponsive` and names its pid. Stop it by hand, then run cleanup again.
- A record that cannot be read, or a count that no record accounts for, refuses with `tripwire_state_unknown`. The instance is still stopped and the evidence kept; the run is not certified.
- Cleanup removes nothing. The records outlive the run.

## The tripwire

`DeviceOpenTripwire.find_spec` in `.claude/skills/verify-logicport/helpers/verify_tripwire.py` sits first in `sys.meta_path` in every harness process, before any import beyond the standard library. It refuses the device driver loads that the pinned SDK's device-open functions execute before anything else:

- `_require_backend` and `_pyftdi_enumerate_urls` in `benchweave_sdk_server/ftdi.py` load `pyftdi`;
- `open_serial_port` and `_pyserial_enumerate` in `benchweave_sdk_server/serial.py` load `serial`.

Those four functions are the only places in the SDK that load a device driver, and no handle or enumeration exists without that load, however a caller holds the function. `tests/test_verify_skill.py` checks both halves of that claim against the installed SDK's source.

### Coverage boundary

The tripwire covers **import-mediated device access in the pinned SDK**: a device open whose driver the SDK loads by importing `pyftdi`, `serial` or `usb`. Two device opens sit outside that fence, and neither exists in the pinned SDK 0.24.0:

- a device open that never imports a driver — a raw device-path open through `os.open` or `ctypes`;
- an unguarded driver library loaded dynamically, outside the three guarded roots.

Security verified the pinned 0.24.0 source before this skill shipped: it opens no `/dev` path, uses no `ctypes`, and reaches no other driver library, and its one dynamic import (`session.py:866`) is off the harness path. The fence is therefore complete for the pinned, reviewed SDK — which is what this skill promises.

Security's trust boundary, verbatim:

> The checkout's own bytes (the skill lives in the repo it verifies — review is the control), the pinned SDK 0.24.0 source, the interpreter/uv environment, and the local account boundary. The tripwire is anti-accident containment for the pinned reviewed SDK, not anti-forgery: it does not see no-import device access, ctypes, unguarded driver roots, or processes outside the two harness processes.

In one line: the tripwire is **anti-accident containment for the pinned, reviewed SDK, not anti-forgery**. It covers import-mediated device access only; a future SDK that opened a device without importing a guarded driver would not be caught by it. An SDK upgrade that moves or adds a driver load turns `test_the_tripwire_covers_every_device_driver_load_in_the_pinned_sdk` red until the tripwire is re-reviewed.

A tripwire that is not first, or that a driver preceded, is `unknown`, and every command fails on it.

## Helpers

- `helpers/verify_logicport.py` is the entry point: `doctor`, `launch`, `drive`, `tripwire-control`, `cleanup`. Run it as shown above, from the checkout root.
- `helpers/verify_instance.py` is the run-owned instance. Only `launch` starts it, with `python -I`. Do not run it by hand.
- `helpers/verify_support.py` and `helpers/verify_tripwire.py` are modules. They hold the evidence allowlist, the ownership checks and the tripwire.
- `fixtures/capture-read-samples.json` is the capture fixture the skill owns.

## Reports and exit codes

- 0 passed, 1 refused or failed, 2 usage error.
- Data goes to stdout and a refusal to stderr. A failed command prints nothing to stdout.
- Without `--json` a report is one `key: value` line per field. With `--json` it is one JSON object: on stdout when the command passed, on stderr when it refused.
- `--verbose` prints the traceback of an internal error. `--help` lists the options. There is no option for a provider or a device.
- `device_open_attempts` in a report is the count the reporting process saw. `EVIDENCE_FIELDS` is the schema of every record.

A refusal names a stable code, and its fix under `fix`. The full list is `REFUSAL_FIXES` in `helpers/verify_support.py`.

## Report

When the run ends, report three things, and nothing else as proof:

- What ran: the commands, their exit codes, the run id and the commit you verified.
- What was checked: the `status` of each step, `device_open_attempts`, and `run.attempts` from the cleanup.
- What was not proven: the known problems on the feature pages that apply, and every feature you did not drive.

## Known limits

- macOS and Linux only: the instance lock and the control socket need `flock` and a Unix socket on a local filesystem.
- The control socket's path must stay under 100 bytes. On a checkout with a long path, pass a short `--run-id`. Doctor reports the room it has under `control_socket.headroom_bytes`.
- Each feature is driven once per run, and the control runs once per run: the script is finite. Start a new run to drive again.
- An instance with no cleanup keeps running. There is no idle timeout.
- The entry point drives `capture` only. For the descriptor, the adapter's own suite and the plugin UI, run the commands on the feature pages.

## Feature map

`.claude/skills/verify-logicport/features/` holds one page per user-facing feature: `capture`, `descriptor`, `adapter` and plugin UI. Read [`features/README.md`](features/README.md) for the index. Each page gives the sub-features, the path to the feature, the drive steps and the known problems. A change is proved against this map when a run drives the entry point of every feature it touches.
