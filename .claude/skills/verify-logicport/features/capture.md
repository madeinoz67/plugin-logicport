# capture

Reading captured samples from the LogicPort. The adapter drains the sample planes and decodes the columns. The OTDP class chain (`configure`, `arm`, `fetch`, `abort`) is the host-facing name of the same job.

## Sub-features

- **`invoke` `read_samples`**: one trigger-position read, then five planes on each of two pages, de-interleaved and run-length decoded. Served. This is the capture this skill drives.
- **`read` `trigger_position`** and **`read` `status`**: single framed register reads through the proven reply grammar. Served.
- **`otdp.logic_analyser.configure/1.0.0`**: refuses `UNSUPPORTED`. The class-rate destination is not decoded.
- **`otdp.logic_analyser.arm/1.0.0`**: refuses `UNSUPPORTED`. No wire source for the armed state is proven.
- **`otdp.logic_analyser.fetch/1.0.0`** and **`otdp.logic_analyser.abort/1.0.0`**: `fetch` needs an acquisition that `configure` cannot create. `abort` sends the C3 stop frame.

## Path to the feature

- `src/logicport_plugin/adapter.py`: `_action_read_samples` (the drain), `_class_configure`, `_class_arm`, `_class_fetch` and `_class_abort`.
- `src/logicport_plugin/protocol.py`: `deinterleave_pages`, `decode_columns` and the reply grammar.
- `src/logicport_plugin/descriptor.json`: the `invoke` operation and its 60000 ms timeout.
- `.claude/skills/verify-logicport/fixtures/capture-read-samples.json`: the scripted capture this skill drives.

## How to get to it (user POV)

An operator of a host (the gateway or the standalone server) asks the plugin for an acquisition. The host sends the class actions, or the typed `read_samples` action, and shows the decoded columns.

## Driving it

Launch, drive, clean up, from the checkout root:

```sh
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py launch
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py drive --run-id <run-id> --feature capture
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py cleanup --run-id <run-id>
```

Expected end state:

- `drive` exits 0 with `status: "captured"` and `device_open_attempts: 0`.
- `.verify/<run-id>/capture.json` holds `matches_expected: true`, `scripted: 33`, `transfers: 33`, `pending: 0`, `column_count: 8` and `total_samples: 12`.
- `cleanup` exits 0, and `capture.json` is still there.

Refusal arms, each in its own run with `launch --fixture <file>`:

- A fixture with the last exchange removed refuses `capture_failed`.
- A fixture with one exchange added refuses `exchanges_not_consumed`.
- A fixture with another `expected.result` refuses `capture_mismatch`.

The adapter's own tests for this feature:

```sh
uv run pytest -q tests/test_plugin.py -k read_samples
```

## Known problems

- The class chain cannot be driven end to end. `configure` and `arm` refuse, so `fetch` never has an acquisition. Only `read_samples` proves a capture.
- The capture has no completion gate. The adapter records `logicport.capture_gate` with `source: null` and drains without waiting, and a dataset it builds reports `completion_proven: false`.
- The fixture is synthetic. It proves the exchange logic and the decode through the adapter. It does not prove device timing, the FPGA load or the bitstream.
- This skill drives only `read_samples`. A fixture cannot request another action.
- One capture per run: the script is finite, and a second `drive` refuses `capture_already_driven`.
