#!/usr/bin/env python3
"""Stage 2 of learn-folder: check extractor output and merge it into concepts.json.

  merge_concepts.py check <subject-dir> [--batch batch-003]
      Validate .learn/extract/<batch>.json against the batch it came from.
  merge_concepts.py merge <subject-dir>
      Merge every batch output into .learn/concepts.json: de-duplicate concepts by
      name/alias, keep ids stable across runs, drop source references to changed or
      deleted files, resolve depends_on names to ids, and record the hash of every
      file that was extracted. Writes .learn/merge-report.json.

Exit status: 0 ok · 1 problems found (details on stdout) · 2 missing state.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from learnlib import (ROOT_ID, SCHEMA, die, key_variants, load_json, now_iso,  # noqa: E402
                      save_json, slugify, subject_arg)

MAX_DEF_WORDS = 80
MAX_ALT_DEFS = 3
_PAREN_RE = re.compile(r"^(.*?)\s*\(([^()]+)\)\s*$")


def _is_abbrev(abbr: str, base: str) -> bool:
    """'WAL' abbreviates 'Write-Ahead Log', 'TID' abbreviates 'Tuple Identifier'; 'MVC' doesn't abbreviate 'Model'."""
    letters = [ch for ch in abbr.lower() if ch.isalnum()]
    text = base.lower()
    if not letters or not text or letters[0] != text[0]:
        return False
    pos = 0
    for ch in letters:
        pos = text.find(ch, pos)
        if pos < 0:
            return False
        pos += 1
    return True


def name_keys(name: str, loose: bool = False) -> set[str]:
    """Lookup keys for a name. 'Base (ABBR)' also matches 'Base' and 'ABBR' when ABBR abbreviates
    Base, or always when loose (used for prerequisite names, where a wrong match is harmless)."""
    keys = set(key_variants(name))
    m = _PAREN_RE.match(name)
    if m:
        base, inner = m.group(1).strip(), m.group(2).strip()
        if base and (loose or _is_abbrev(inner, base)):
            keys |= key_variants(base) | key_variants(inner)
    return keys


def check_batch(subj, batch: dict, manifest: dict) -> tuple[list[str], list[str], dict | None]:
    errs: list[str] = []
    warns: list[str] = []
    path = subj.p("extract", f"{batch['id']}.json")
    if not path.exists():
        return [f"output file missing: {path}"], [], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"{path.name} is not valid JSON: {exc}"], [], None
    if not isinstance(data, dict):
        return [f"{path.name} must contain a JSON object"], [], None

    in_batch: list[str] = []
    for it in batch["items"]:
        if it["file"] not in in_batch:
            in_batch.append(it["file"])
    mfiles = manifest.get("files", {})

    reported: dict[str, str] = {}
    files = data.get("files")
    if not isinstance(files, list):
        errs.append("'files' must be a list with one entry per file in the batch")
        files = []
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("file"), str):
            errs.append("every 'files' entry needs a 'file' string")
            continue
        fn = f["file"]
        if fn not in in_batch:
            errs.append(f"files: '{fn}' is not in this batch (use the item's 'file' value exactly)")
            continue
        status = f.get("status", "ok")
        if status not in ("ok", "unreadable"):
            errs.append(f"files: '{fn}' has status '{status}' (use 'ok' or 'unreadable')")
        if status == "unreadable" and not f.get("reason"):
            errs.append(f"files: '{fn}' is marked unreadable without a 'reason'")
        reported[fn] = status
    for fn in in_batch:
        if fn not in reported:
            errs.append(f"files: no entry for '{fn}'")

    concepts = data.get("concepts")
    if not isinstance(concepts, list):
        errs.append("'concepts' must be a list")
        concepts = []
    cited: Counter = Counter()
    for i, c in enumerate(concepts):
        if not isinstance(c, dict):
            errs.append(f"concepts[{i}] must be an object")
            continue
        where = f"concepts[{i}] ({c.get('name')!r})"
        name, definition = c.get("name"), c.get("definition")
        if not isinstance(name, str) or not name.strip():
            errs.append(f"{where}: 'name' is required")
        elif len(name) > 120:
            errs.append(f"{where}: name is longer than 120 characters")
        if not isinstance(definition, str) or not definition.strip():
            errs.append(f"{where}: 'definition' is required")
        elif len(definition.split()) > MAX_DEF_WORDS:
            warns.append(f"{where}: definition has {len(definition.split())} words (aim for 60 or fewer)")
        for key in ("aliases", "depends_on"):
            v = c.get(key, [])
            if v is not None and (not isinstance(v, list) or not all(isinstance(x, str) for x in v)):
                errs.append(f"{where}: '{key}' must be a list of strings")
        sources = c.get("sources")
        if not isinstance(sources, list) or not sources:
            errs.append(f"{where}: 'sources' must be a non-empty list")
            continue
        for j, s in enumerate(sources):
            sw = f"{where} sources[{j}]"
            if not isinstance(s, dict) or not isinstance(s.get("file"), str):
                errs.append(f"{sw}: needs a 'file'")
                continue
            fn = s["file"]
            if fn not in in_batch:
                errs.append(f"{sw}: '{fn}' is not a file in this batch")
                continue
            cited[fn] += 1
            for key in ("lines", "pages"):
                if key not in s:
                    continue
                r = s[key]
                if not (isinstance(r, list) and len(r) == 2 and all(isinstance(x, int) for x in r)
                        and 1 <= r[0] <= r[1]):
                    errs.append(f"{sw}: '{key}' must be [start, end] with 1 <= start <= end")
                    continue
                total = mfiles.get(fn, {}).get(key)
                if total and r[1] > total:
                    warns.append(f"{sw}: {key} {r} run past the end ({total}); will be clipped")
    for fn in in_batch:
        if reported.get(fn) == "ok" and not cited[fn]:
            errs.append(f"'{fn}' is marked ok but no concept cites it. Record what it teaches "
                        f"(at minimum, what the file is and what it is for)")
    if data.get("batch") not in (None, batch["id"]):
        warns.append(f"'batch' says {data.get('batch')!r}, expected {batch['id']!r}")
    return errs, warns, data


def _clip(src: dict, mfile: dict) -> dict:
    out = {"file": src["file"]}
    for key in ("lines", "pages"):
        if isinstance(src.get(key), list) and len(src[key]) == 2:
            a, b = src[key]
            total = mfile.get(key)
            if total:
                b = min(b, total)
                a = min(a, b)
            out[key] = [a, b]
    if isinstance(src.get("section"), str) and src["section"].strip():
        out["section"] = " ".join(src["section"].split())[:160]
    return out


def _src_key(s: dict) -> tuple:
    return (s["file"], tuple(s.get("lines") or ()), tuple(s.get("pages") or ()))


def _add_unique(lst: list, items) -> None:
    for x in items:
        if x not in lst:
            lst.append(x)


def cmd_check(subj, batch_id: str | None) -> int:
    manifest = load_json(subj.p("manifest.json")) or die("manifest.json missing; run inventory.py first")
    batches = (load_json(subj.p("batches.json")) or {}).get("batches", [])
    if batch_id:
        batches = [b for b in batches if b["id"] == batch_id]
        if not batches:
            die(f"no batch '{batch_id}' in batches.json")
    failed = 0
    for b in batches:
        errs, warns, data = check_batch(subj, b, manifest)
        n = len((data or {}).get("concepts") or [])
        status = "FAIL" if errs else "ok"
        print(f"{b['id']}: {status} · {n} concepts · {len({it['file'] for it in b['items']})} files")
        for e in errs:
            print(f"  error: {e}")
        for w in warns:
            print(f"  warning: {w}")
        failed += bool(errs)
    if failed:
        print(f"{failed} of {len(batches)} batch(es) need fixing")
        return 1
    return 0


def cmd_merge(subj) -> int:
    manifest = load_json(subj.p("manifest.json")) or die("manifest.json missing; run inventory.py first")
    batches = (load_json(subj.p("batches.json")) or {}).get("batches", [])
    changes = load_json(subj.p("changes.json")) or {}
    mfiles = manifest["files"]

    outputs, problems = [], []
    for b in batches:
        errs, _warns, data = check_batch(subj, b, manifest)
        if errs:
            problems.extend(f"{b['id']}: {e}" for e in errs)
        else:
            outputs.append((b, data))
    if problems:
        print("Not merging; fix these batch outputs first:")
        for p in problems:
            print(f"  {p}")
        return 1

    cat = load_json(subj.p("concepts.json")) or {
        "schema": SCHEMA, "subject": subj.name, "extracted": {}, "extract_issues": {}, "concepts": {}}
    cat.setdefault("extracted", {})
    cat.setdefault("extract_issues", {})
    concepts: dict[str, dict] = cat.setdefault("concepts", {})
    pending = {it["file"] for b in batches for it in b["items"]}
    deleted = set(changes.get("deleted", []))
    touched = pending | deleted

    # 1. Forget what changed or deleted files said; those files are re-read now.
    lost_all: set[str] = set()
    for cid, c in concepts.items():
        if cid == ROOT_ID or c.get("origin") == "structure":
            continue
        before = c.get("sources", [])
        after = [s for s in before if s["file"] not in touched]
        if len(after) != len(before):
            c["sources"] = after
            if not after:
                lost_all.add(cid)

    def build_index() -> dict[str, str]:
        idx: dict[str, str] = {}
        for cid, c in concepts.items():
            if cid == ROOT_ID:
                continue
            for v in sorted(name_keys(c["name"])):
                idx.setdefault(v, cid)
        for cid, c in concepts.items():
            if cid == ROOT_ID:
                continue
            for a in c.get("aliases", []):
                for v in key_variants(a):
                    idx.setdefault(v, cid)
        return idx

    index = build_index()
    added, refreshed, extended = [], set(), set()
    reset_done: set[str] = set()

    # 2. Add this run's concepts, merging duplicates.
    for b, data in outputs:
        for f in data.get("files", []):
            if f.get("status") == "unreadable":
                cat["extract_issues"][f["file"]] = f.get("reason", "")
            else:
                cat["extract_issues"].pop(f["file"], None)
        for c in data.get("concepts", []):
            name = " ".join(c["name"].split())
            aliases = [" ".join(a.split()) for a in (c.get("aliases") or []) if a and a.strip()]
            cid = next((index[v] for v in sorted(name_keys(name)) if v in index), None)
            if cid is None:
                cid = next((index[v] for a in aliases for v in sorted(key_variants(a)) if v in index), None)
            sources = [_clip(s, mfiles.get(s["file"], {})) for s in c["sources"]]
            definition = " ".join(c["definition"].split())
            if cid is None:
                cid = slugify(name)
                n = 2
                while cid in concepts or cid == ROOT_ID:
                    cid = f"{slugify(name)}-{n}"
                    n += 1
                concepts[cid] = {"name": name, "aliases": [], "definition": definition, "alt_definitions": [],
                                 "sources": [], "depends_on_names": [], "origin": "extract"}
                added.append(cid)
                reset_done.add(cid)
            cc = concepts[cid]
            if cid in lost_all and cid not in reset_done:
                # Everything we knew came from files that changed: take the new reading.
                cc["definition"], cc["alt_definitions"], cc["depends_on_names"] = definition, [], []
                reset_done.add(cid)
                refreshed.add(cid)
            elif definition != cc["definition"] and definition not in cc.setdefault("alt_definitions", []):
                if len(cc["alt_definitions"]) < MAX_ALT_DEFS:
                    cc["alt_definitions"].append(definition)
                if cid not in added and cid not in refreshed:
                    extended.add(cid)
            _add_unique(cc.setdefault("aliases", []),
                        [a for a in aliases + ([name] if name != cc["name"] else [])
                         if a.casefold() != cc["name"].casefold()])
            known = {_src_key(s) for s in cc["sources"]}
            for s in sources:
                if _src_key(s) not in known:
                    cc["sources"].append(s)
                    known.add(_src_key(s))
            _add_unique(cc.setdefault("depends_on_names", []),
                        [" ".join(d.split()) for d in (c.get("depends_on") or []) if d and d.strip()])
            for v in sorted(name_keys(name) | {v for a in aliases for v in key_variants(a)}):
                index.setdefault(v, cid)

    # 3. Concepts whose every source changed and were not found again are gone.
    removed = sorted(cid for cid, c in concepts.items()
                     if cid != ROOT_ID and c.get("origin") != "structure" and not c.get("sources"))
    for cid in removed:
        del concepts[cid]

    # 4. Resolve prerequisite names to ids.
    index = build_index()
    for cid, c in concepts.items():
        if cid == ROOT_ID or c.get("origin") == "structure":
            continue
        ids, external = [], []
        for dep in c.get("depends_on_names", []):
            target = next((index[v] for v in sorted(key_variants(dep)) if v in index), None)
            if target is None:
                target = next((index[v] for v in sorted(name_keys(dep, loose=True)) if v in index), None)
            if target is None and slugify(dep) in concepts:
                target = slugify(dep)
            if target is None:
                external.append(dep)
            elif target != cid and target not in ids:
                ids.append(target)
        c["depends_on"], c["depends_on_external"] = ids, external

    # 5. Remember which file versions are now in the catalog.
    for fn in pending:
        if fn in mfiles and mfiles[fn].get("sha256"):
            cat["extracted"][fn] = mfiles[fn]["sha256"]
    for fn in deleted:
        cat["extracted"].pop(fn, None)
        cat["extract_issues"].pop(fn, None)
    cat["merged_at"] = now_iso()
    save_json(subj.p("concepts.json"), cat)

    report = {
        "merged_at": cat["merged_at"], "batches": len(outputs), "files": len(pending), "deleted_files": sorted(deleted),
        "added": sorted(added), "removed": removed, "refreshed": sorted(refreshed - set(removed)),
        "extended": sorted(extended - set(removed)),
        "total": sum(1 for cid in concepts if cid != ROOT_ID and concepts[cid].get("origin") != "structure"),
    }
    save_json(subj.p("merge-report.json"), report)
    print(f"merged {len(outputs)} batch(es) from {len(pending)} file(s) into concepts.json")
    print(f"  concepts: {report['total']} total · {len(added)} added · {len(report['refreshed'])} refreshed · "
          f"{len(report['extended'])} extended · {len(removed)} removed")
    if cat["extract_issues"]:
        print("  files the extractors could not read: " +
              "; ".join(f"{k} ({v})" for k, v in sorted(cat["extract_issues"].items())))
    if removed:
        print("  removed ids: " + ", ".join(removed[:30]) + (" ..." if len(removed) > 30 else ""))
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["check", "merge"])
    ap.add_argument("subject_dir")
    ap.add_argument("--batch", help="check only this batch id")
    args = ap.parse_args()
    subj = subject_arg(args.subject_dir)
    sys.exit(cmd_check(subj, args.batch) if args.command == "check" else cmd_merge(subj))


if __name__ == "__main__":
    main()
