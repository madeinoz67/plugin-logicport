# descriptor

The OTDP descriptor: the plugin's contract with its host. It declares the identity, the capabilities and their operations, the channels and parameters, and the transport provider the plugin pins.

## Sub-features

- **Identity**: manufacturer `Intronix`, model `LogicPort`, firmware policy `commissioned`. The adapter's static `identify` answers the same two names.
- **Capabilities and operations**: `identify`, `read`, `write`, `invoke` and `reset`, each with a declared timeout (1000, 2500, 1000, 60000 and 5000 ms).
- **Transport provider pin**: a custom transport pinned to `otdp.transport.ftdi-control/1.1.0`, resolved to a contained contract file and its SHA-256.
- **Profiles, channels and parameters**: what a host shows an operator, and what an action accepts.

## Path to the feature

- `src/logicport_plugin/descriptor.json`
- `src/logicport_plugin/contracts/ftdi-control-1.1.0.json`: the pinned transport contract.
- `src/logicport_plugin/logicport-profile.json`: the profile catalog the descriptor refers to.
- `tests/test_descriptor_truth.py`: the descriptor's own tests.

## How to get to it (user POV)

A host loads the plugin through its descriptor. An author edits it after a change to an action, a parameter, a channel or the transport pin.

## Driving it

The checks are offline. Run them from the checkout root:

```sh
uv run benchweave-sdk check src/logicport_plugin/descriptor.json
uv run benchweave-sdk doctor .
uv run pytest -q tests/test_descriptor_truth.py
```

Expected end state:

- `check` exits 0 and prints that the schema and the basic S01/S02/S04 checks passed.
- `doctor` exits 0 and reports that the scaffold version matches the installed SDK.
- The tests exit 0: 15 passed.

This skill's entry point reads the descriptor too. `doctor` refuses `descriptor_unverifiable` when the file cannot be read or declares no identity. `launch` reports ready only when the adapter's `identify` answers the declared manufacturer and model.

## Known problems

- `check` is partial. It covers the descriptor schema and S01, S02 and S04. The S01–S18, C01–C12 and M01–M14 obligations and all hardware evidence are recorded separately.
- `benchweave-sdk doctor` is a report, never a failure.
- The entry point does not drive this feature. Run the three commands and report their exit codes.
