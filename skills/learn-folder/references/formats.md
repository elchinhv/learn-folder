# learn-folder state files

Everything lives in `<vault>/<name>/.learn/`. Obsidian ignores dot-folders, so none of this shows in the vault or the Graph View. Scripts own most files; subagents write only `extract/*.json`, `structure.json` and the notes.

| File | Written by | Read by | What it holds |
|---|---|---|---|
| `manifest.json` | inventory.py | everything | Every source file: size, sha256, kind, `status` (readable / unreadable / skipped) with a `reason`, how to read it (`via`, `read_path`, `lines`, `pages`). Also `source_root`, counts, skipped folders. |
| `text/<path>.txt` | inventory.py | extractors, briefs | UTF-8 conversions of docx, pptx, xlsx, odt/odp/ods, epub, ipynb, html, rtf, non-UTF-8 text and (with `pdftotext`) PDFs. PDF text has `=== Page N ===` markers, slides have `=== Slide N ===`. |
| `changes.json` | inventory.py | orchestrator | `mode` (first-run / update) and the new, changed and deleted files since they were last extracted. |
| `batches.json` | inventory.py | extractors, merge | Extraction batches for new and changed files. Items: `file`, `read`, `via`, optional `lines`/`pages`, `sample`. Re-running inventory with no source changes keeps the same batches and their outputs. |
| `extract/<batch>.json` | concept-extractor | merge | `files` (one status per file) and `concepts` (`name`, `aliases`, `definition`, `sources`, `depends_on` as names). Schema in `agents/concept-extractor.md`. |
| `concepts.json` | merge_concepts.py, then plan.py build | plan, validate | The concept catalog keyed by id, plus `extracted` (sha256 per merged file) and `extract_issues`. After `build`, each concept also carries the hierarchy: `role` (root / node / folded), `summary`, `children`, `parents`, `covers`, `covered_by`, `depth`, `home`, `note`, `note_sources`, `reexplain`. The root has id `_root`. |
| `merge-report.json` | merge_concepts.py | structurer, orchestrator | Concept ids `added`, `removed`, `refreshed` and `extended` by the last merge. |
| `concepts-compact.md` | plan.py compact | structurer | One line per concept: id, name, short definition, files, prerequisites. |
| `structure.json` | outline-structurer (or the orchestrator for small edits) | plan.py | The hierarchy decisions: `root`, `nodes` (`summary`, `children`, `covers`), `new_concepts`, `merge`, `names` (retitles). Schema in `agents/outline-structurer.md`. |
| `outline.md` | plan.py build | the user, at the checkpoint | Indented tree, one line per note with its summary, sources, folded concepts and restated prerequisites; shared notes marked; changes since the last approval. |
| `approval.json` | plan.py approve | plan.py briefs | Hash of the approved `outline.md` and a snapshot of the approved structure. `briefs` refuses to run unless the current outline matches. |
| `tasks/write-NN.md`, `tasks.json` | plan.py briefs | note-writer, plan.py done | One brief per note: target path, exact frontmatter, concept, parent context, fold-ins, restatements, child links, source excerpts. `tasks.json` tracks each task's status and lists stale notes. |
| `validation.json`, `coverage.md` | validate.py | orchestrator, the user | Result of the last full validation (with a digest of the notes it checked) and the human-readable coverage report. |
| `build-snapshot.json`, `runs.json` | plan.py finalize | plan.py briefs (next run) | Per-note fingerprints used to find affected notes on the next run, and a run history. |
| `trash/<timestamp>/` | plan.py prune | the user | Notes removed from the outline, moved here instead of deleted. |

## Rules the scripts enforce

- **Structure** (`plan.py check`): known ids only; every concept is a node or folded into one; at most 7 children per note; no cycles; every node reachable from the root; summaries present.
- **Placement** (`plan.py build`): a note with children is `<folder>/<Name>/<Name>.md`, a leaf is `<folder>/<Name>.md`, the root is `<name>/<name>.md`. A note with several parents lives in the folder of their nearest common ancestor. `reexplain` lists the prerequisites (`depends_on`) a note relies on that it neither covers nor links to as a direct child.
- **Notes** (`validate.py`): see the docstring at the top of `scripts/validate.py`.
