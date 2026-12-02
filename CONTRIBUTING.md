# Contributing

## Setup

There is nothing to install: all code is Python standard library (3.9 or newer). Node.js 18+ is needed only for the Parts Library panel test.

```sh
git clone https://github.com/dkfpv/fusion-toolkit
cd fusion-toolkit
python3 install.py --dev        # links the add-ins and commands to this checkout
python3 -m unittest discover -s tests -t .
node tests/parts/panel.test.js
```

The add-ins are symlinked into Fusion's AddIns folder, so Fusion runs the code in your checkout. After an edit, `fusion-dev reload` restarts them (see the README).

## Layout

| Path | Contents |
|---|---|
| `kicad_fusion_sync/sexpr.py` | S-expression reader that keeps source positions, so edits replace exact spans. |
| `kicad_fusion_sync/model.py` | KiCad data: footprints, outline, fingerprints, and the two writers (`patch_footprints`, `replace_edges`). |
| `kicad_fusion_sync/core.py` | Baseline, three-way diff, send, receive, rollback, exports. No Fusion API. |
| `kicad_fusion_sync/cli.py` | `kicad-fusion-sync`. |
| `addins/KiCadFusionSync/` | The Fusion side: reads and moves occurrences, the panel, the local HTTP bridge. |
| `fusion_parts/`, `addins/FusionPartsLibrary/` | Parts Library. |
| `fusion_dev/`, `addins/FusionToolkitDev/` | Developer reload helper. |
| `tests/` | Unit tests. Fusion code runs against small fakes of the Fusion API. |

The core talks to Fusion only through `call_fusion_bridge(action, payload)`. The command line sends that over HTTP to the add-in; the add-in replaces it with a direct call when it runs the core itself. The operations are listed in the [specification](docs/kicad-sync/SPECIFICATION.md).

## Rules the sync code keeps

These are what make the tool safe to point at a real board. A change that breaks one needs a very good reason.

1. **Only `push_fusion_to_kicad` and `rollback_kicad_pcb` write the PCB**, always through a snapshot, a checksum comparison and an atomic replace. Everything else reads.
2. **A write may change only what was selected.** `_validate_preservation` compares every other node before and after. Do not weaken it to make an edit pass.
3. **Fusion API calls run on Fusion's main thread.** Worker threads may read files and run `kicad-cli`, then hand over through the custom event queue.
4. **Nothing is applied without review.** The watcher reports changes; it never moves geometry or writes files.
5. **A failed operation leaves the baseline alone.** Advance it only for the items that were actually accepted.
6. **Footprint fingerprints are stored in users' baselines.** Changing how `geometry_sha256` is computed makes every linked footprint look modified. `test_fingerprint_matches_text_normalisation` guards the definition.
7. **Do not guess identities.** Components are linked by UUID after an unambiguous first match; an ambiguous case stays unlinked and is reported.

## Tests

- Write the test with the change. Core behaviour goes in `tests/kicad_sync/test_sync.py` (a fake Fusion state), add-in behaviour in `tests/kicad_sync/test_addin.py` (fake Fusion API objects).
- The fakes prove logic, not Fusion. Anything that touches real geometry, timeline or UI behaviour also needs the matching live check in [docs/testing.md](docs/testing.md); say in the pull request which live checks you ran.
- Performance matters on real boards: a 15 MB PCB has millions of tokens. Avoid parsing the file more than once per operation (`test_board_is_parsed_once_per_saved_version`).

## Pull requests

- One topic per pull request, with a subject line that names the tool (`KiCad sync: …`, `Parts Library: …`).
- Update the user documentation and `CHANGELOG.md` when behaviour changes. Messages shown to users should say what to do next.
- CI runs the unit tests on macOS and Linux.

Open problems worth picking up are in [docs/kicad-sync/KNOWN-ISSUES.md](docs/kicad-sync/KNOWN-ISSUES.md).
