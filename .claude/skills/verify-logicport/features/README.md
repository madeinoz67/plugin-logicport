# Feature map — the LogicPort plugin

One page per user-facing feature. Each answers, from the operator's point of view: what it is, where it lives, how to drive it without hardware, and what is not proven.

| Feature | Path | Driven by | Proof that it works |
| --- | --- | --- | --- |
| [capture](capture.md) | `src/logicport_plugin/adapter.py`: `read_samples` and the class chain | this skill: `launch`, `drive --feature capture`, `cleanup` | `capture.json` shows the expected result and every exchange consumed |
| [descriptor](descriptor.md) | `src/logicport_plugin/descriptor.json` | `benchweave-sdk check`, `benchweave-sdk doctor`, `tests/test_descriptor_truth.py` | each exits 0; this skill's `doctor` and `launch` read the descriptor |
| [adapter](adapter.md) | `src/logicport_plugin/adapter.py` | this skill's whole path (open, identify, execute, close) and `tests/test_plugin.py` | `ready.json` and `close.json`; the suite passes |
| [plugin UI](plugin-ui.md) | `src/logicport_plugin/presentation.json`, `src/logicport_plugin/ui/` | `benchweave-sdk check-ui`, `check-preset`, `tests/test_presentation_preview.py` | each exits 0; rendering is not driven |

A change is proved against this map when a run drives the entry point of every feature it touches. Driving `capture` alone understates the surface. The other three pages carry their own commands, and the entry point does not run them.
