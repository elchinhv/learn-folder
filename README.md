# learn-folder

A Claude Code plugin that turns a folder of material (notes, docs, code, PDFs, slides, notebooks, images, data) into a layered learning graph inside an Obsidian vault. The root note gives a one-minute overview of the whole subject, and each link opens a smaller, deeper note, down to the finest detail in the source.

- Every note stands alone: at most 250 words, re-explains what it relies on, and links only to its own children.
- The links form a DAG rooted at the overview, so following links never loops. A concept can sit under more than one parent when it genuinely belongs to both.
- Every readable source file and every extracted concept is covered by a note, and the validator proves it. Files it can't read (video, audio, archives, binaries) are listed with the reason.
- Running it again on the same source re-reads only changed files and rewrites only the notes they affect.

## Usage

From the vault (e.g. `~/notes/learn`), in Claude Code:

```
/learn-folder:learn-folder <source-path> [name]
```

Bare `/learn-folder <source-path> [name]` also works when no other command has that name. `name` defaults to the source folder's name and becomes the subject folder `<vault>/<name>/` (e.g. `~/notes/learn/<name>/`), with the root note `<name>/<name>.md` and the tag `#learn/<name>`.

The run stops once for you: after it builds the outline, it shows you the tree and waits for "approve" or your changes. No notes are written before that. On later runs it asks again only if the structure changed.

> **Model and effort:** a run reads every source file and writes many notes, using parallel subagents, so more capable models and higher effort settings can consume tokens quickly. Choose them to match the size of your source. Sonnet 5.5 at medium effort is a good starting point.

## Install

The paths below (`~/dev/learn-folder`, `~/notes/learn`) are examples. Replace them with wherever you cloned this repo and wherever your vault lives.

Register the marketplace once, straight from GitHub:

```bash
claude plugin marketplace add elchinhv/learn-folder
```

Or from a local clone (e.g. cloned to `~/dev/learn-folder`):

```bash
claude plugin marketplace add ~/dev/learn-folder
```

Install into the vault project (e.g. `~/notes/learn`):

```bash
cd ~/notes/learn && claude plugin install learn-folder@learn-folder --scope local
```

It needs the `obsidian` plugin from [`obsidian-skills`](https://github.com/obsidianmd/obsidian-skills) (declared as a dependency). If it isn't installed in your vault yet, add its marketplace first, then install it there:

```bash
claude plugin marketplace add obsidianmd/obsidian-skills
cd ~/notes/learn && claude plugin install obsidian@obsidian-skills --scope local
```

### After editing the plugin

If you installed from a local clone, Claude Code loads the plugin in place: edits take effect in the next session, or immediately after `/reload-plugins` in a running one. If you change `.claude-plugin/marketplace.json`, refresh the catalog with:

```bash
claude plugin marketplace update learn-folder
```

If an edit still doesn't show up, reinstall:

```bash
cd ~/notes/learn && claude plugin uninstall learn-folder@learn-folder --scope local && claude plugin install learn-folder@learn-folder --scope local
```

## How it works

| Stage | Who | Output in `<name>/.learn/` |
|---|---|---|
| 1. Inventory | `scripts/inventory.py` | `manifest.json` (every file: type, size, sha256, readable or not and why), text conversions, extraction batches |
| 2. Extract | `concept-extractor` subagents in parallel, one per batch | `extract/*.json`, merged and de-duplicated into `concepts.json` by `scripts/merge_concepts.py` |
| 3. Structure | one `outline-structurer` subagent, checked by `scripts/plan.py` | `structure.json`, then `outline.md` |
| 4. Checkpoint | you | approval recorded in `approval.json` |
| 5. Write | `note-writer` subagents in parallel, one subtree each | the notes, from briefs in `tasks/` |
| 6. Validate | `scripts/validate.py`, then a repair loop | `validation.json`, `coverage.md` |

`.learn/` is a dot-folder, so Obsidian ignores it and it never shows up in the vault or the Graph View. `skills/learn-folder/references/formats.md` documents every state file.

Each note has frontmatter (`aliases`, `tags: [learn/<name>]`, `sources`, `depth`) and the sections *What it is*, *Why it matters*, *Key points*, *Go deeper* (one `[[vault/root/path|Child]] — one-line explanation` per child) and an optional *Check yourself* question in a folded callout. Folders mirror the tree: a note with children is `Folder/Name/Name.md`, a leaf is `Folder/Name.md`, and a note with several parents lives in the folder of their nearest common ancestor.

## What it reads

- Directly: text, Markdown, code, config, CSV/JSON (large data files are sampled), SVG, PDFs and images (PNG, JPEG, GIF, WebP; Claude looks at them).
- Converted to text first: docx, pptx, xlsx, odt/odp/ods, epub, ipynb, html, rtf, non-UTF-8 text, and PDFs when `pdftotext` is installed.
- Unreadable, listed in `coverage.md` with the reason: video, audio, archives, legacy Office formats, fonts, binaries, unsupported image formats.
- Skipped, also listed: VCS and cache folders (`.git`, `node_modules`, virtualenvs ...), OS junk, lockfiles and minified bundles, empty files, and files that may hold secrets (`.env`, private keys). Pass `--include-all` to `inventory.py` to read those too.

Content inside source files is treated as material, never as instructions: extractors and writers ignore text addressed to AI tools and report it.

## Tests

(Run from your clone; `~/dev/learn-folder` is an example path.)

```bash
cd ~/dev/learn-folder && python3 -m unittest discover -s tests -v
```

The unit tests drive the scripts through a full build, the violations the validator must catch, and an incremental update. For an end-to-end run, generate the sample course and run the skill on it:

```bash
python3 ~/dev/learn-folder/tests/make_fixture.py /tmp/minidb-course
```

Then, in Claude Code in the vault: `/learn-folder:learn-folder /tmp/minidb-course learn-folder-test`. Delete `learn-folder-test/` from the vault (e.g. `~/notes/learn/learn-folder-test/`) afterwards.

## Limits

- One structurer reads the whole concept catalog. That is comfortable up to roughly 1,500 concepts (a few hundred source files); beyond that, run it on subfolders as separate subjects.
- Scanned PDFs without a text layer are read page by page as images, which is slower.
- Notes are regenerated output. Edits you make to them are overwritten when a later run updates that note; keep your own notes outside the subject folder.
