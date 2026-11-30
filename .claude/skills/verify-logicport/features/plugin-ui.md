# plugin UI

The plugin's presentation set: the envelope, the presets, the settings schema, the fixtures and the binding catalogue that a host renders for an operator.

## Sub-features

- **Presentation envelope**: what the plugin shows, and which members it binds.
- **Presets**: `cmos-5v`, `default-timing`, `fast-capture` and `ttl-edge-trigger`. Each is a complete settings file that applies the `otdp.logic_analyser.configure/1.0.0` envelope.
- **Settings schema**: the settings a preset must satisfy.
- **Example fixtures**: a normal state and a warning state.
- **Binding catalogue and class reference**: what the presentation may bind to.

## Path to the feature

- `src/logicport_plugin/presentation.json`
- `src/logicport_plugin/ui/`: the manifest, the presets, the fixtures and the settings schema.
- `src/logicport_plugin/ui/settings/logic-analyser-configure.schema.json`
- `src/logicport_plugin/ui/fixtures/`
- `src/logicport_plugin/binding-catalogue.json`
- `src/logicport_plugin/ui/class-reference.json`
- `tests/test_presentation_preview.py`: the offline preview contract test.

## How to get to it (user POV)

An operator opens the plugin's page on a host and applies a preset. An author edits the presentation after a change to a control, a reading or a preset.

## Driving it

The checks are offline. Run them from the checkout root:

```sh
uv run benchweave-sdk check-ui src/logicport_plugin/presentation.json --descriptor src/logicport_plugin/descriptor.json --resources src/logicport_plugin --catalogue src/logicport_plugin/binding-catalogue.json
uv run benchweave-sdk check-preset src/logicport_plugin/ui/presets/cmos-5v.json --descriptor src/logicport_plugin/descriptor.json --settings-schema src/logicport_plugin/ui/settings/logic-analyser-configure.schema.json
```

Repeat `check-preset` with `default-timing`, `fast-capture` and `ttl-edge-trigger` in place of `cmos-5v`. The preview contract:

```sh
uv run pytest -q tests/test_presentation_preview.py
```

Expected end state:

- `check-ui` exits 0 and prints that the offline presentation checks passed.
- Each `check-preset` exits 0 and prints `envelope applied: otdp.logic_analyser.configure/1.0.0`.
- The test exits 0: 1 passed.

## Known problems

- **This skill does not drive the plugin UI.** The entry point proves capture only. Run the commands above and report their exit codes.
- **Visual confirmation needs a browser, and this skill adds no browser step.** `benchweave-sdk preview-ui <project>` serves the pages on the standalone host. That host is outside this skill's fence (ADR 0011 chose the fixture-only adapter runner, not a host with a simulator), so no command here starts it.
- Every preset applies the class configure envelope. The adapter refuses that action at run time with `UNSUPPORTED`, so a preset proves its settings file, never a capture.
- A clean check is not an admission, and not an approval to apply settings.
