# terminal-counter example plugin (migrated)

This is the Phase 9-D migration of the trusted in-process example
(`examples/terminal_counter.py` + `forgemind.plugins.TerminalCounter`)
into a catalog plugin package:

```text
terminal_counter_plugin/
  forgemind-plugin.json          manifest (observer API 1.0,
                                 subprocess minimum, container supported)
  terminal_counter/
    __init__.py
    plugin.py                    standalone runner-protocol factory
  README.md                      this file
```

The old example keeps working unchanged. What changed in the
migration, step by step (design §2.13):

1. **Manifest first.** `forgemind-plugin.json` declares the plugin ID,
   a strict SemVer version, the `terminal_counter.plugin:build`
   entrypoint, observer API `1.0` (the current host API), the three
   terminal event types, no requested/required capabilities,
   `subprocess` isolation minimum with `container` also in the
   supported set (since Phase 10.11: a host may require container
   and upgrade this plugin into the gated bubblewrap guest; the
   minimum is unchanged, so the default route stays subprocess),
   and resource declarations equal to the default runner limits
   the conformance report binds. Nothing is
   auto-discovered: a host operator still installs and enables it
   explicitly through the local catalog.
2. **No host imports.** `plugin.py` uses only the standard library.
   The subprocess runner loads it from the catalog payload, so it
   cannot import `forgemind` or receive host objects; events arrive
   as the redacted four-field projection (`id`, `type`,
   `created_at`, `reason_code`).
3. **Runner lifecycle.** The factory returns an object with
   `initialize(context, config)`, `start()`, `on_event(event)`,
   `health()`, `drain(deadline_seconds)`, `stop(reason)` and
   `close()`. Counts are in-memory only; the plugin requests no
   `state.*`/`network.egress`/`tool.invoke`/`secret.use` capability,
   so it runs under the current broker-less subprocess runner.
   `health()` returns the counts for in-process inspection, but the
   runner discards plugin health payloads by design -- the host sees
   delivery statistics, not plugin internals.
4. **Container upgrade.** With `host_minimum="container"`, a
   `BubblewrapRunner`, and fresh conformance evidence,
   `plugin_container.open_plugin_runner` runs this same package in
   the gated bubblewrap guest (payload read-only at `/plugin`);
   gate failure refuses and never downgrades. That is bubblewrap
   isolation, not a container security guarantee. microVM
   isolation, signatures, a registry, and persistent state are
   not implemented. `subprocess` here is fault isolation for a
   trusted plugin, not a security sandbox.

## Package and run it locally

The catalog installs a local wheel whose root contains
`forgemind-plugin.json`, the `terminal_counter/` package, and one
`.dist-info` directory. Build that wheel with the standard library:

```python
import zipfile
from pathlib import Path

root = Path("examples/terminal_counter_plugin")
entries = {
    "forgemind-plugin.json": (root / "forgemind-plugin.json").read_bytes(),
    "terminal_counter/__init__.py":
        (root / "terminal_counter/__init__.py").read_bytes(),
    "terminal_counter/plugin.py":
        (root / "terminal_counter/plugin.py").read_bytes(),
    "terminal_counter-1.0.0.dist-info/METADATA":
        b"Name: terminal-counter\nVersion: 1.0.0\n",
    "terminal_counter-1.0.0.dist-info/WHEEL": b"Wheel-Version: 1.0\n",
    "terminal_counter-1.0.0.dist-info/RECORD": b"",
}
with zipfile.ZipFile("terminal_counter-1.0.0.whl", "w") as archive:
    for name, data in entries.items():
        archive.writestr(name, data)
```

Then install, enable, and run it through the catalog and runner:

```python
from forgemind.plugin_catalog import PluginCatalog
from forgemind.plugin_runner import PluginEvent, SubprocessPluginRunner

catalog = PluginCatalog("plugin-catalog")
catalog.install_wheel("terminal_counter-1.0.0.whl")   # ends disabled
catalog.prepare_enable("terminal-counter")            # contract checks

runner = SubprocessPluginRunner.from_catalog(catalog, "terminal-counter")
runner.start()
outcome = runner.deliver(PluginEvent(
    id="evt-1", type="task.completed", created_at=1700000000.0))
print(outcome.status)                 # "delivered"
print(runner.health().stats.delivered)  # 1
runner.shutdown()
```

`tests/test_phase9_conformance.py` exercises exactly this path
against the files in this directory, and the offline conformance
suite (`forgemind.plugin_conformance.run_conformance`) can be run
against the built wheel. A passing conformance report is a local
contract check, not a security certification.

To run it in the container instead, pass the gated evidence:

```python
from forgemind.conformance_gate import build_report
from forgemind.host_conformance import run_combined_conformance
from forgemind.l2_runner import BubblewrapRunner
from forgemind.plugin_container import open_plugin_runner

bwrap = BubblewrapRunner()
report = build_report(bwrap, run_combined_conformance(bwrap))
runner = open_plugin_runner(
    catalog, "terminal-counter", host_minimum="container",
    bubblewrap_runner=bwrap, evidence=report)
runner.start()  # same deliver/health/drain/shutdown lifecycle
```
