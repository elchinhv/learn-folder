#!/usr/bin/env python3
"""Stage 6 of learn-folder: validate the generated notes against the plan.

  validate.py <subject-dir>                 every check; writes .learn/validation.json and .learn/coverage.md
  validate.py <subject-dir> --task write-03 only that task's notes, local rules (for note writers)

Checks: every link points to an existing note · every note is reachable from the root ·
the link graph has no cycles · every link is a parent->child edge in concepts.json and every
such edge is linked · frontmatter (aliases, tags, sources, depth) · required sections ·
body word limit and child-link limit · folded concepts and restated prerequisites are named ·
coverage: every readable source file and every concept is covered by a note's sources ·
unreadable and skipped files are listed in coverage.md with the reason.

Exit status: 0 pass · 1 problems found · 2 missing state or bad arguments.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from learnlib import (DEFAULT_MAX_CHILDREN, DEFAULT_MAX_WORDS, ROOT_ID, count_words, die,  # noqa: E402
                      drop_lines, find_cycle, find_section, headings, load_json, mentions, norm_text,
                      notes_digest, notes_on_disk, now_iso, parse_frontmatter, parse_md_links,
                      parse_wikilinks, reachable, save_json, sha256_text, split_frontmatter, subject_arg,
                      term_variants, visible_text, write_text)

GO_LINE_RE = re.compile(r"^\s*[-*+]\s+\[\[[^\]]+\]\]\s*(?:—|–|-{1,2})\s*(\S.*)$")
DEPENDENT_RE = re.compile(
    r"\b(as (?:explained|described|mentioned|discussed|noted|shown|covered|seen|defined) "
    r"(?:above|earlier|before|previously|in the (?:parent|previous|next|other) (?:note|section))"
    r"|see (?:the )?(?:parent|previous|next|other|related) note|in the (?:previous|next|parent) note"
    r"|in this note|this note (?:covers|explains|describes|is about))\b", re.I)
SECTION_RULES = [
    ("What it is", ("what it is",)),
    ("Why it matters", ("why it matters", "mental model")),
    ("Key points", ("key points",)),
]


class Report:
    def __init__(self):
        self.errors: list[tuple[str, str]] = []
        self.warnings: list[tuple[str, str]] = []

    def err(self, where: str, msg: str) -> None:
        self.errors.append((where, msg))

    def warn(self, where: str, msg: str) -> None:
        self.warnings.append((where, msg))

    def print_grouped(self, limit: int | None = 400) -> None:
        groups: dict[str, list[str]] = defaultdict(list)
        for where, msg in self.errors:
            groups[where].append(f"  error: {msg}")
        for where, msg in self.warnings:
            groups[where].append(f"  warning: {msg}")
        printed = 0
        for where in sorted(groups, key=lambda w: (w == "coverage", w)):
            if limit is not None and printed >= limit:
                print(f"... output truncated; see .learn/validation.json for all {len(self.errors)} errors")
                return
            print(where)
            for line in groups[where]:
                print(line)
                printed += 1


class Plan:
    def __init__(self, subj):
        self.subj = subj
        self.cat = load_json(subj.p("concepts.json")) or die("concepts.json missing; nothing to validate")
        self.manifest = load_json(subj.p("manifest.json")) or die("manifest.json missing")
        self.concepts = self.cat.get("concepts", {})
        if ROOT_ID not in self.concepts:
            die("the outline has not been built (plan.py build) so there is nothing to validate against")
        self.nodes = {nid: c for nid, c in self.concepts.items() if c.get("role") in ("root", "node")}
        self.by_note = {c["note"]: nid for nid, c in self.nodes.items()}
        self.subject = self.cat["subject"]
        self.tag = f"learn/{self.subject}"


def _variants(c: dict) -> set[str]:
    return term_variants(c["name"], c.get("aliases", []))


def check_note(plan: Plan, nid: str, rep: Report, mode: str = "full",
               max_words: int = DEFAULT_MAX_WORDS, max_children: int = DEFAULT_MAX_CHILDREN) -> dict | None:
    """Check one note. Returns {'links', 'sources', 'words'} or None if the file is missing."""
    c = plan.nodes[nid]
    rel = c["note"]
    path = plan.subj.vault / rel
    if not path.exists():
        rep.err(rel, f"note file is missing (planned for '{c['name']}')")
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    fm_text, body = split_frontmatter(text)

    # Frontmatter
    fm: dict = {}
    if fm_text is None:
        rep.err(rel, "no YAML frontmatter: the note must start with the block given in the brief")
    else:
        fm, problems = parse_frontmatter(fm_text)
        for p in problems:
            rep.err(rel, p)
    aliases = fm.get("aliases")
    if aliases is not None and not isinstance(aliases, list):
        rep.err(rel, "frontmatter 'aliases' must be a list")
    tags = fm.get("tags")
    if not isinstance(tags, list) or plan.tag not in [str(t).lstrip("#") for t in tags]:
        rep.err(rel, f"frontmatter 'tags' must be a list that includes {plan.tag}")
    sources = fm.get("sources")
    listed: set[str] = set()
    if sources is None and not c.get("note_sources"):
        sources = []
    if not isinstance(sources, list):
        rep.err(rel, "frontmatter 'sources' must be a list of source paths")
    else:
        listed = {str(s) for s in sources if s is not None}
        mfiles = plan.manifest.get("files", {})
        for s in sorted(set(c.get("note_sources", [])) - listed):
            rep.err(rel, f"frontmatter 'sources' is missing '{s}'")
        for s in sorted(listed - set(c.get("note_sources", []))):
            if s in mfiles:
                rep.warn(rel, f"frontmatter 'sources' lists '{s}', which the outline does not assign to this note")
            else:
                rep.err(rel, f"frontmatter 'sources' lists '{s}', which is not a file in the source folder")
    depth = fm.get("depth")
    if depth != c.get("depth"):
        rep.err(rel, f"frontmatter 'depth' is {depth!r}; expected {c.get('depth')}")

    # Sections
    hs = headings(body)
    titles = [t.casefold() for _lvl, t, _line in hs]
    for label, prefixes in SECTION_RULES:
        if not any(t.startswith(prefixes) for t in titles):
            rep.err(rel, f"missing the '## {label}' section")
    if any(lvl == 1 for lvl, _t, _l in hs):
        rep.warn(rel, "has an H1 heading; Obsidian already shows the file name as the title")
    go_span = find_section(body, lambda t: t.casefold().startswith("go deeper"))
    children = c.get("children", [])
    if children and go_span is None:
        rep.err(rel, "missing the '## Go deeper' section with one line per child")

    # Length: everything counts except the frontmatter and the Go deeper heading + child-link lines.
    body_lines = body.split("\n")
    counted = [line for i, line in enumerate(body_lines)
               if not (go_span and go_span[0] <= i < go_span[1] and (i == go_span[0] or GO_LINE_RE.match(line)))]
    words = count_words("\n".join(counted))
    if words > max_words:
        rep.err(rel, f"body has {words} words (limit {max_words}, not counting frontmatter and Go deeper); tighten it")
    what = find_section(body, lambda t: t.casefold().startswith("what it is"))
    if what:
        lines = body.split("\n")[what[0] + 1:what[1]]
        if count_words("\n".join(lines)) > 70:
            rep.warn(rel, "'What it is' runs past two sentences; keep it to one or two")

    # Links
    child_notes = {plan.nodes[ch]["note"]: ch for ch in children if ch in plan.nodes}
    targets: set[str] = set()
    resolved: set[str] = set()          # every link that lands on a note, valid or not (for graph checks)
    for link in parse_wikilinks(body):
        t = link["target"]
        t = t[:-3] if t.lower().endswith(".md") else t
        where = f"line {link['line']}: {link['raw']}"
        if (t + ".md") in plan.by_note or (plan.subj.vault / (t + ".md")).is_file():
            resolved.add(t + ".md")
        if link["embed"]:
            rep.err(rel, f"{where}: embeds are not allowed; notes link only to their children")
            continue
        if not t.startswith(plan.subject + "/"):
            rep.err(rel, f"{where}: not a vault-root path link; child links look like [[{plan.subject}/...|Name]]")
            continue
        target_note = t + ".md"
        if target_note not in child_notes:
            if target_note in plan.by_note:
                other = plan.nodes[plan.by_note[target_note]]["name"]
                rep.err(rel, f"{where}: links to '{other}', which is not a child of this note; only "
                             f"parent->child links are allowed, so restate the idea here instead")
            else:
                rep.err(rel, f"{where}: target is not a note in this subject")
            continue
        targets.add(target_note)
        if mode == "full" and not (plan.subj.vault / target_note).exists():
            rep.err(rel, f"{where}: target note does not exist")
    for link in parse_md_links(body):
        if not link["external"]:
            rep.err(rel, f"line {link['line']}: Markdown link to '{link['url']}'; use only the child wikilinks from the brief")
    for note, ch in child_notes.items():
        if note not in targets:
            rep.err(rel, f"Go deeper is missing the child link [[{note[:-3]}|{plan.nodes[ch]['name']}]]")
    if len(targets) > max_children:
        rep.err(rel, f"links to {len(targets)} children (max {max_children})")

    if go_span:
        go_lines = body.split("\n")[go_span[0] + 1:go_span[1]]
        items = 0
        for line in go_lines:
            if not line.strip() or re.match(r"^\s*#", line):
                continue
            m = GO_LINE_RE.match(line)
            if m:
                items += 1
                if len(m.group(1).split()) < 3:
                    rep.warn(rel, f"Go deeper line is too thin to stand alone: {line.strip()[:80]}")
            elif re.match(r"^\s*[-*+]\s", line):
                rep.err(rel, f"Go deeper line must be '- [[link|Child]] — one-line explanation': {line.strip()[:80]}")
            else:
                rep.warn(rel, f"unexpected text in Go deeper: {line.strip()[:80]}")
        if not children and items == 0:
            rep.warn(rel, "leaf note has an empty Go deeper section; remove it")

    # Concepts that must be named in the note
    norm = norm_text(visible_text(body))
    for cv in c.get("covers", []):
        cc = plan.concepts.get(cv)
        if cc and not mentions(norm, _variants(cc)):
            rep.err(rel, f"folded-in concept '{cc['name']}' is never named; explain it in this note by name")
    for rx in c.get("reexplain", []):
        cc = plan.concepts.get(rx)
        if cc and not mentions(norm, _variants(cc)):
            rep.err(rel, f"prerequisite '{cc['name']}' is not restated; this note relies on it, so explain it "
                         f"briefly here by name")
    for m in DEPENDENT_RE.finditer(visible_text(drop_lines(body, go_span))):
        rep.warn(rel, f"'{m.group(0)}' points the reader elsewhere; each note should stand on its own")
    if re.search(r"\b(TODO|TBD|lorem ipsum)\b", body):
        rep.warn(rel, "contains placeholder text (TODO/TBD/lorem ipsum)")
    return {"links": targets, "all_links": resolved, "sources": listed, "words": words}


def run_task(subj, task_id: str, max_words: int, max_children: int) -> Report:
    tasks = load_json(subj.p("tasks.json")) or die("tasks.json missing; run plan.py briefs first")
    task = next((t for t in tasks["tasks"] if t["id"] == task_id), None)
    if task is None:
        die(f"no task '{task_id}' in tasks.json")
    plan = Plan(subj)
    rep = Report()
    for nid in task["nodes"]:
        check_note(plan, nid, rep, "task", max_words, max_children)
    return rep


def run_full(subj, max_words: int, max_children: int) -> tuple[Report, dict, Plan, dict]:
    plan = Plan(subj)
    rep = Report()
    info = {nid: check_note(plan, nid, rep, "full", max_words, max_children) for nid in plan.nodes}

    for rel in notes_on_disk(subj):
        if rel not in plan.by_note:
            rep.err(rel, "note is not in the outline (left over from an earlier build?); "
                         "move it out with plan.py prune")

    edges = {plan.nodes[nid]["note"]: sorted(i["all_links"]) for nid, i in info.items() if i}
    root_note = plan.nodes[ROOT_ID]["note"]
    reach = reachable(edges, root_note) if info.get(ROOT_ID) else set()
    for nid, c in plan.nodes.items():
        if info.get(nid) and c["note"] not in reach:
            rep.err(c["note"], "not reachable from the root note by following links")
    cycle = find_cycle(edges)
    if cycle:
        rep.err(cycle[0], "link cycle: " + " -> ".join(cycle))

    mfiles = plan.manifest.get("files", {})
    issues = plan.cat.get("extract_issues", {})
    readable = sorted(f for f, e in mfiles.items() if e["status"] == "readable" and f not in issues)
    file_notes: dict[str, list[str]] = defaultdict(list)
    for nid, i in info.items():
        if i:
            for s in sorted(i["sources"]):
                file_notes[s].append(nid)
    uncovered_files = [f for f in readable if not file_notes.get(f)]
    for f in uncovered_files:
        rep.err("coverage", f"readable source file '{f}' is not in any note's sources")

    uncovered_concepts = []
    n_concepts = 0
    for cid, c in plan.concepts.items():
        if cid == ROOT_ID:
            continue
        n_concepts += 1
        role = c.get("role")
        holders = [cid] if role == "node" else c.get("covered_by", []) if role == "folded" else []
        if not holders:
            uncovered_concepts.append(cid)
            rep.err("coverage", f"concept '{c['name']}' ({cid}) is not placed in the outline")
            continue
        files = {s["file"] for s in c.get("sources", [])}
        if not any(info.get(h) and (not files or files & info[h]["sources"]) for h in holders):
            uncovered_concepts.append(cid)
            rep.err("coverage", f"concept '{c['name']}' ({cid}) is not covered: no existing note that explains it "
                                f"lists its sources ({', '.join(sorted(files)) or 'none'})")

    counts = plan.manifest.get("counts", {})
    stats = {
        "files_total": counts.get("total", len(mfiles)),
        "files_readable": len(readable) + len(issues),
        "files_readable_covered": len(readable) - len(uncovered_files),
        "files_unreadable": counts.get("unreadable", 0),
        "files_unreadable_by_extractor": len(issues),
        "files_skipped": counts.get("skipped", 0),
        "folders_skipped": len(plan.manifest.get("skipped_dirs", [])),
        "concepts": n_concepts,
        "concepts_covered": n_concepts - len(uncovered_concepts),
        "notes_planned": len(plan.nodes),
        "notes_present": sum(1 for i in info.values() if i),
        "folded_concepts": sum(1 for c in plan.concepts.values() if c.get("role") == "folded"),
        "shared_notes": sum(1 for c in plan.nodes.values() if len(c.get("parents", [])) > 1),
        "max_depth": max(c.get("depth", 0) for c in plan.nodes.values()),
        "max_body_words": max((i["words"] for i in info.values() if i), default=0),
        "errors": len(rep.errors),
        "warnings": len(rep.warnings),
    }
    return rep, stats, plan, {"file_notes": file_notes, "uncovered_files": uncovered_files,
                              "uncovered_concepts": uncovered_concepts}


def _cell(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def write_coverage(subj, plan: Plan, rep: Report, stats: dict, extra: dict, status: str) -> Path:
    mfiles = plan.manifest.get("files", {})
    concepts = plan.concepts
    root = concepts[ROOT_ID]
    issues = plan.cat.get("extract_issues", {})
    lines = [
        f"# Coverage report: {root['name']}",
        "",
        f"Status: **{status.upper()}** · checked {now_iso()} · subject `{plan.subject}/` · "
        f"source `{plan.manifest.get('source_root')}`",
        "",
        "| Measure | Count |",
        "|---|---|",
        f"| Source files found | {stats['files_total']} |",
        f"| Readable | {stats['files_readable']} |",
        f"| Readable and covered by a note | {stats['files_readable_covered']} |",
        f"| Readable but unreadable in practice (extractor) | {stats['files_unreadable_by_extractor']} |",
        f"| Unreadable | {stats['files_unreadable']} |",
        f"| Skipped files / folders | {stats['files_skipped']} / {stats['folders_skipped']} |",
        f"| Concepts | {stats['concepts']} |",
        f"| Concepts covered | {stats['concepts_covered']} |",
        f"| Notes | {stats['notes_present']} of {stats['notes_planned']} |",
        f"| Concepts folded into notes | {stats['folded_concepts']} |",
        f"| Shared notes (several parents) | {stats['shared_notes']} |",
        f"| Max depth / longest note body (words) | {stats['max_depth']} / {stats['max_body_words']} |",
        "",
    ]
    if extra["uncovered_files"] or extra["uncovered_concepts"]:
        lines += ["## Not covered", ""]
        lines += [f"- file `{f}`" for f in extra["uncovered_files"]]
        lines += [f"- concept **{concepts[c]['name']}** (`{c}`)" for c in extra["uncovered_concepts"]]
        lines.append("")
    unreadable = [(f, e) for f, e in sorted(mfiles.items()) if e["status"] == "unreadable"]
    lines += ["## Unreadable files", ""]
    if unreadable or issues:
        lines += ["| File | Type | Reason |", "|---|---|---|"]
        lines += [f"| `{_cell(f)}` | {e.get('kind', '?')} | {_cell(e.get('reason', ''))} |" for f, e in unreadable]
        lines += [f"| `{_cell(f)}` | {mfiles.get(f, {}).get('kind', '?')} | extractor: {_cell(r)} |"
                  for f, r in sorted(issues.items())]
    else:
        lines.append("None.")
    lines.append("")
    skipped = [(f, e) for f, e in sorted(mfiles.items()) if e["status"] == "skipped"]
    dirs = plan.manifest.get("skipped_dirs", [])
    lines += ["## Skipped files and folders", ""]
    if skipped or dirs:
        lines += ["| Path | Reason |", "|---|---|"]
        lines += [f"| `{_cell(d['path'])}/` | {_cell(d['reason'])} |" for d in dirs]
        lines += [f"| `{_cell(f)}` | {_cell(e.get('reason', ''))} |" for f, e in skipped]
    else:
        lines.append("None.")
    lines += ["", "## Source file → notes", "", "| File | Covered by |", "|---|---|"]
    for f, e in sorted(mfiles.items()):
        if e["status"] == "readable" and f not in issues:
            names = ", ".join(concepts[n]["name"] for n in extra["file_notes"].get(f, [])) or "**not covered**"
            lines.append(f"| `{_cell(f)}` | {_cell(names)} |")
    lines += ["", f"## Validation: {len(rep.errors)} error(s), {len(rep.warnings)} warning(s)", ""]
    lines += [f"- error · `{w}`: {_cell(m)}" for w, m in rep.errors[:200]]
    lines += [f"- warning · `{w}`: {_cell(m)}" for w, m in rep.warnings[:200]]
    if not rep.errors and not rep.warnings:
        lines.append("All checks passed with no warnings.")
    path = subj.p("coverage.md")
    write_text(path, "\n".join(lines) + "\n")
    return path


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("subject_dir")
    ap.add_argument("--task", help="check only the notes of this writing task (local rules)")
    ap.add_argument("--max-words", type=int, default=DEFAULT_MAX_WORDS)
    ap.add_argument("--max-children", type=int, default=DEFAULT_MAX_CHILDREN)
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("--limit", type=int, default=400, help="max problem lines to print")
    args = ap.parse_args()
    subj = subject_arg(args.subject_dir)

    if args.task:
        rep = run_task(subj, args.task, args.max_words, args.max_children)
        if args.json:
            print(json.dumps({"status": "fail" if rep.errors else "pass",
                              "errors": [{"where": w, "message": m} for w, m in rep.errors],
                              "warnings": [{"where": w, "message": m} for w, m in rep.warnings]}, indent=2))
        else:
            print(f"{args.task}: {'FAIL' if rep.errors else 'PASS'} · {len(rep.errors)} error(s), {len(rep.warnings)} warning(s)")
            rep.print_grouped(args.limit)
        sys.exit(1 if rep.errors else 0)

    rep, stats, plan, extra = run_full(subj, args.max_words, args.max_children)
    status = "fail" if rep.errors else "pass"
    outline = subj.p("outline.md")
    save_json(subj.p("validation.json"), {
        "status": status, "checked_at": now_iso(), "notes_digest": notes_digest(subj),
        "outline_sha256": sha256_text(outline.read_text(encoding="utf-8")) if outline.exists() else None,
        "stats": stats,
        "errors": [{"where": w, "message": m} for w, m in rep.errors],
        "warnings": [{"where": w, "message": m} for w, m in rep.warnings],
    })
    cov = write_coverage(subj, plan, rep, stats, extra, status)
    if args.json:
        print(json.dumps({"status": status, "stats": stats}, indent=2))
    else:
        print(f"{status.upper()}: {len(rep.errors)} error(s), {len(rep.warnings)} warning(s) across "
              f"{stats['notes_present']}/{stats['notes_planned']} notes")
        print(f"coverage: {stats['files_readable_covered']}/{stats['files_readable'] - stats['files_unreadable_by_extractor']} "
              f"readable files · {stats['concepts_covered']}/{stats['concepts']} concepts · "
              f"{stats['files_unreadable']} unreadable and {stats['files_skipped']} skipped files listed in {cov}")
        rep.print_grouped(args.limit)
    sys.exit(1 if rep.errors else 0)


if __name__ == "__main__":
    main()
