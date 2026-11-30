# adapter

The plugin's adapter: the API 1.1 surface a host binds to. It accepts host services at `open`, serves requests through `execute`, and closes the bound transport at `close`.

## Sub-features

- **Lifecycle**: `open` binds the host services and does no device I/O. `close` closes the bound transport and tolerates a repeated call.
- **`identify`**: static. It answers the commissioned identity and transmits nothing.
- **`read`**: `status`, `trigger_position`, `frequency_a` to `frequency_d`.
- **`write`**: `rate_hz` and `threshold_v`.
- **`invoke`**: `configure_fpga`, `set_trigger`, `set_trigger_position`, `configure_sequencer`, `stop`, `resync`, `read_samples`, `read_counter` and the class actions.
- **Failure envelopes**: a refused operation reports `status: "error"` with a code (`INVALID_ARGUMENT`, `UNSUPPORTED`, `TIMEOUT`, `TRANSPORT_ERROR`, `PROTOCOL_ERROR`, `INTERNAL_ERROR`). An error after dispatch reports `status: "unknown"`.
- **Evidence records**: the adapter records what it saw on the wire through `record_evidence`, for example `logicport.capture_gate`.

## Path to the feature

- `src/logicport_plugin/adapter.py`: `Plugin` and `create_plugin`.
- `src/logicport_plugin/protocol.py`: the frames and the transaction builders the adapter sends.
- `tests/test_plugin.py`: the adapter's tests against the SDK's mocks.

## How to get to it (user POV)

An operator never calls the adapter. The host does: the SDK's `PluginSession` opens it, runs the establishment `identify`, and serves each request.

## Driving it

This skill's whole path is one adapter lifecycle, over the scripted mock host:

```sh
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py launch
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py drive --run-id <run-id> --feature capture
uv run python .claude/skills/verify-logicport/helpers/verify_logicport.py cleanup --run-id <run-id>
```

Expected end state:

- `launch` exits 0. `.verify/<run-id>/ready.json` shows `adapter_opened: true`, the identify answer, `transfers: 0` and `pending: 33`: open did no I/O, and identify transmitted nothing.
- `drive` exits 0: one request went through `execute`.
- `cleanup` exits 0. `.verify/<run-id>/close.json` shows `adapter_closed: true` and `transport_closed: true`.

The adapter's own suite, against the SDK's mocks:

```sh
uv run pytest -q tests/test_plugin.py
```

It exits 0: 54 passed, 1 skipped. The skip is the full FPGA load, which needs the vendor bitstream.

## Known problems

- Nothing inside `src/logicport_plugin/` calls `Plugin.open`, `Plugin.execute` or `Plugin.close`. Only a host does. A change to the lifecycle is proven by this skill or by a host, and never by the plugin's own code paths.
- The live transport is outside this skill. The adapter is proven over the scripted mock only (ADR 0011).
- `configure_fpga` needs the vendor `.ccf` bitstream, which is never bundled. Its full test is the one that is skipped.
- The class `configure` and `arm` actions refuse `UNSUPPORTED`. See the capture page.
