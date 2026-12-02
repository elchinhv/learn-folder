#!/usr/bin/env python3
"""Tests for the learn-folder scripts (standard library only).

Run:  python3 -m unittest discover -s learn-folder/tests -v
Each test builds a throwaway vault and source folder in a temp dir, plays the part of
the extractor, structurer and writer subagents with canned output, and checks what the
scripts accept and reject.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
import struct
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import learnlib  # noqa: E402
import plan as planmod  # noqa: E402


def run(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], capture_output=True, text=True)


def tiny_png() -> bytes:
    raw = b"\x00\xff\x00\x00"
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


CONCEPTS = {
    "intro.md": [("Widget", "A widget is the unit being studied.", [], [1, 3]),
                 ("Gadget", "A gadget combines widgets.", ["Widget"], [4, 6])],
    "deep/parts.md": [("Sprocket", "A sprocket turns a gadget.", ["Gadget"], [1, 2]),
                      ("Cog", "A cog is a small sprocket tooth.", ["Sprocket"], [3, 4]),
                      ("Shared Spring", "A spring used by gadgets and sprockets.", [], [5, 6])],
    "deep/code.py": [("Spin function", "spin() rotates a sprocket.", ["Sprocket"], [1, 2])],
    "diagram.png": [("Assembly diagram", "The picture shows how parts connect.", [], None)],
}

STRUCTURE = {
    "root": {"name": "Widget Science", "summary": "How widgets, gadgets and sprockets fit together.",
             "definition": "Widget science studies small mechanical parts.", "children": ["widget", "machines"]},
    "new_concepts": {"machines": {"name": "Machines", "definition": "Things built from widgets."}},
    "nodes": {
        "widget": {"summary": "The basic unit.", "children": ["shared-spring"], "covers": ["assembly-diagram"]},
        "machines": {"summary": "What you build from widgets.", "children": ["gadget", "sprocket"]},
        "gadget": {"summary": "Widgets combined.", "children": ["shared-spring"]},
        "sprocket": {"summary": "Turns a gadget.", "children": [], "covers": ["cog", "spin-function"]},
        "shared-spring": {"summary": "A spring used in two places.", "children": []},
    },
}


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="learn-folder-test-"))
        self.vault = self.tmp / "vault"
        (self.vault / ".obsidian").mkdir(parents=True)
        self.src = self.tmp / "src"
        (self.src / "deep").mkdir(parents=True)
        (self.src / ".git").mkdir()
        (self.src / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        (self.src / "intro.md").write_text("# Intro\nWidgets are units.\n\n## Gadgets\nGadgets combine widgets.\nMore.\n")
        (self.src / "deep" / "parts.md").write_text("Sprockets\nturn gadgets.\nCogs\nare teeth.\nSprings\nare shared.\n")
        (self.src / "deep" / "code.py").write_text("def spin(s):\n    return s.rotate()\n")
        (self.src / "diagram.png").write_bytes(tiny_png())
        (self.src / "talk.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(64))
        (self.src / ".env").write_text("TOKEN=not-a-real-token\n")
        (self.src / ".DS_Store").write_bytes(b"\x00\x01")
        (self.src / "empty.txt").write_text("")
        self.subj_dir = self.vault / "widgets"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers -----------------------------------------------------------------
    def inventory(self, *extra):
        r = run("inventory.py", "--vault", str(self.vault), "--source", str(self.src), "--name", "widgets", *extra)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def state(self, name):
        return json.loads((self.subj_dir / ".learn" / name).read_text())

    def fake_extract(self, only=None):
        batches = self.state("batches.json")["batches"]
        out_dir = self.subj_dir / ".learn" / "extract"
        out_dir.mkdir(exist_ok=True)
        for b in batches:
            files = sorted({it["file"] for it in b["items"]})
            concepts = []
            for f in files:
                for name, d, deps, lines in (CONCEPTS if only is None else only).get(f, []):
                    src = {"file": f}
                    if lines:
                        src["lines"] = lines
                    concepts.append({"name": name, "aliases": [], "definition": d, "sources": [src], "depends_on": deps})
            (out_dir / f"{b['id']}.json").write_text(json.dumps(
                {"batch": b["id"], "files": [{"file": f, "status": "ok"} for f in files], "concepts": concepts}))

    def build_to_approved(self):
        self.inventory()
        self.fake_extract()
        r = run("merge_concepts.py", "merge", str(self.subj_dir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (self.subj_dir / ".learn" / "structure.json").write_text(json.dumps(STRUCTURE))
        r = run("plan.py", "build", str(self.subj_dir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run("plan.py", "approve", str(self.subj_dir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run("plan.py", "briefs", str(self.subj_dir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def write_notes(self, only=None):
        cat = self.state("concepts.json")
        manifest = self.state("manifest.json")
        concepts = cat["concepts"]
        for nid, c in concepts.items():
            if c.get("role") not in ("root", "node") or (only and nid not in only):
                continue
            fm = planmod.note_frontmatter(nid, c, cat["subject"], manifest)
            named = [concepts[x]["name"] for x in c.get("covers", []) + c.get("reexplain", [])]
            body = ["", "## What it is", f"{c['name']} is a part of widget science.", "",
                    "## Why it matters", "Think of it as one gear in a clock.", "", "## Key points"]
            body += [f"- {n}: explained right here." for n in named] or ["- It does one job well."]
            if c.get("children"):
                body += ["", "## Go deeper"]
                body += [f"- [[{concepts[ch]['note'][:-3]}|{concepts[ch]['name']}]] — what this part does and why"
                         for ch in c["children"]]
            path = self.vault / c["note"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(fm + "\n" + "\n".join(body) + "\n")

    def validate(self):
        return run("validate.py", str(self.subj_dir))

    # tests -------------------------------------------------------------------
    def test_inventory_classifies(self):
        self.inventory()
        files = self.state("manifest.json")["files"]
        self.assertEqual(files["intro.md"]["status"], "readable")
        self.assertEqual(files["diagram.png"]["via"], "image")
        self.assertEqual(files["talk.mp4"]["status"], "unreadable")
        self.assertEqual(files[".env"]["status"], "skipped")
        self.assertEqual(files[".DS_Store"]["status"], "skipped")
        self.assertEqual(files["empty.txt"]["status"], "skipped")
        self.assertNotIn(".git/HEAD", files)
        self.assertTrue(all(len(e.get("sha256", "")) == 64 for e in files.values()))

    def test_refuses_foreign_folder(self):
        self.subj_dir.mkdir()
        (self.subj_dir / "My own note.md").write_text("mine")
        r = run("inventory.py", "--vault", str(self.vault), "--source", str(self.src), "--name", "widgets")
        self.assertEqual(r.returncode, 3)

    def test_merge_check_catches_missing_file_citation(self):
        self.inventory()
        self.fake_extract(only={"intro.md": CONCEPTS["intro.md"]})
        r = run("merge_concepts.py", "check", str(self.subj_dir))
        self.assertEqual(r.returncode, 1)
        self.assertIn("no concept cites it", r.stdout)

    def test_structure_errors(self):
        self.inventory()
        self.fake_extract()
        run("merge_concepts.py", "merge", str(self.subj_dir))
        cat = self.state("concepts.json")
        bad = json.loads(json.dumps(STRUCTURE))
        bad["nodes"]["sprocket"]["children"] = ["machines"]          # cycle
        del bad["nodes"]["sprocket"]["covers"]                       # unplaced cog / spin
        errs, _w, _m = planmod.analyze(cat, bad)
        text = "\n".join(errs)
        self.assertIn("cycle", text)
        self.assertIn("not placed", text)
        wide = json.loads(json.dumps(STRUCTURE))
        wide["root"]["children"] = ["widget", "machines"] + [f"g{i}" for i in range(7)]
        wide["new_concepts"].update({f"g{i}": {"name": f"G{i}", "definition": "x"} for i in range(7)})
        wide["nodes"].update({f"g{i}": {"summary": "s", "children": []} for i in range(7)})
        errs, _w, _m = planmod.analyze(cat, wide)
        self.assertTrue(any("children (max 7)" in e for e in errs), errs)

    def test_briefs_refuse_missing_or_changed_source(self):
        self.build_to_approved()
        (self.src / "deep" / "code.py").write_text("changed\n")
        r = run("plan.py", "briefs", str(self.subj_dir))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("changed since the inventory", r.stdout)
        (self.src / "intro.md").unlink()
        r = run("plan.py", "briefs", str(self.subj_dir))
        self.assertIn("missing", r.stdout)

    def test_rename_through_names(self):
        self.inventory()
        self.fake_extract()
        run("merge_concepts.py", "merge", str(self.subj_dir))
        struct = json.loads(json.dumps(STRUCTURE))
        struct["names"] = {"gadget": "Gadgets"}
        (self.subj_dir / ".learn" / "structure.json").write_text(json.dumps(struct))
        r = run("plan.py", "build", str(self.subj_dir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        g = self.state("concepts.json")["concepts"]["gadget"]
        self.assertEqual((g["name"], g["note"]), ("Gadgets", "widgets/Machines/Gadgets/Gadgets.md"))
        self.assertIn("Gadget", g["aliases"])

    def test_full_flow_and_violations(self):
        self.build_to_approved()
        cat = self.state("concepts.json")
        c = cat["concepts"]
        # shared node lives in the nearest common ancestor's folder (the root folder)
        self.assertEqual(c["shared-spring"]["note"], "widgets/Shared Spring.md")
        self.assertEqual(sorted(c["shared-spring"]["parents"]), ["gadget", "widget"])
        self.assertEqual(c["sprocket"]["note"], "widgets/Machines/Sprocket.md")
        self.assertEqual(c["_root"]["note"], "widgets/widgets.md")
        self.assertEqual(c["sprocket"]["depth"], 2)
        self.assertIn("gadget", c["sprocket"]["reexplain"])     # sprocket depends on its sibling
        self.assertEqual(c["cog"]["role"], "folded")

        self.write_notes()
        r = self.validate()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cov = (self.subj_dir / ".learn" / "coverage.md").read_text()
        self.assertIn("talk.mp4", cov)
        self.assertIn("video", cov)

        def expect(fragment, mutate):
            self.write_notes()
            mutate()
            r = self.validate()
            self.assertEqual(r.returncode, 1, f"expected failure for {fragment}\n{r.stdout}")
            self.assertIn(fragment, r.stdout)

        sprocket = self.vault / c["sprocket"]["note"]
        gadget = self.vault / c["gadget"]["note"]
        machines = self.vault / c["machines"]["note"]
        root = self.vault / c["_root"]["note"]
        expect("not a child of this note", lambda: sprocket.write_text(
            sprocket.read_text() + f"\nSee [[{c['gadget']['note'][:-3]}|Gadget]].\n"))
        expect("link cycle", lambda: (sprocket.write_text(sprocket.read_text() + f"\n[[{c['machines']['note'][:-3]}|Machines]]\n")))
        expect("missing the child link", lambda: machines.write_text(
            machines.read_text().replace(f"- [[{c['sprocket']['note'][:-3]}|Sprocket]] — what this part does and why\n", "")))
        expect("words (limit 250", lambda: gadget.write_text(gadget.read_text() + "\n" + "word " * 260 + "\n"))
        expect("is missing 'deep/parts.md'", lambda: sprocket.write_text(sprocket.read_text().replace("  - deep/parts.md\n", "")))
        expect("not reachable from the root", lambda: root.write_text(
            root.read_text().replace(f"- [[{c['machines']['note'][:-3]}|Machines]] — what this part does and why\n", "")))
        expect("never named", lambda: sprocket.write_text(sprocket.read_text().replace("- Cog: explained right here.\n", "")))
        expect("not restated", lambda: sprocket.write_text(sprocket.read_text().replace("- Gadget: explained right here.\n", "")))
        expect("note file is missing", lambda: sprocket.unlink())
        expect("not in the outline", lambda: (self.vault / "widgets" / "Stray.md").write_text("x"))
        (self.vault / "widgets" / "Stray.md").unlink()

    def test_incremental_update(self):
        self.build_to_approved()
        self.write_notes()
        self.assertEqual(self.validate().returncode, 0)
        r = run("plan.py", "finalize", str(self.subj_dir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        before = {p: p.read_text() for p in self.subj_dir.rglob("*.md") if ".learn" not in p.parts}

        (self.src / "deep" / "code.py").write_text("def spin(s):\n    return s.rotate(2)\n")
        self.inventory()
        ch = self.state("changes.json")
        self.assertEqual(ch["changed"], ["deep/code.py"])
        self.assertEqual(ch["new"], [])
        self.assertEqual(len(self.state("batches.json")["batches"]), 1)
        self.assertEqual(self.state("batches.json")["batches"][0]["items"][0]["known_concepts"], ["Spin function"])
        self.fake_extract()
        self.assertEqual(run("merge_concepts.py", "merge", str(self.subj_dir)).returncode, 0)
        self.assertEqual(run("plan.py", "check", str(self.subj_dir)).returncode, 0)
        self.assertEqual(run("plan.py", "build", str(self.subj_dir)).returncode, 0)
        r = run("plan.py", "approve", str(self.subj_dir), "--if-unchanged")
        self.assertEqual(r.returncode, 0, r.stdout)
        r = run("plan.py", "briefs", str(self.subj_dir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        tasks = self.state("tasks.json")["tasks"]
        touched = sorted(n for t in tasks for n in t["nodes"])
        self.assertEqual(touched, ["sprocket"])           # only the note that covers code.py
        after = {p: p.read_text() for p in self.subj_dir.rglob("*.md") if ".learn" not in p.parts}
        self.assertEqual(before, after)                     # briefs never touch notes

        # A structural change needs the user's approval again.
        struct = json.loads(json.dumps(STRUCTURE))
        struct["nodes"]["sprocket"]["covers"] = ["cog"]
        struct["nodes"]["spin-function"] = {"summary": "Rotates a sprocket.", "children": []}
        struct["nodes"]["sprocket"]["children"] = ["spin-function"]
        (self.subj_dir / ".learn" / "structure.json").write_text(json.dumps(struct))
        self.assertEqual(run("plan.py", "build", str(self.subj_dir)).returncode, 0)
        r = run("plan.py", "approve", str(self.subj_dir), "--if-unchanged")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertEqual(run("plan.py", "briefs", str(self.subj_dir)).returncode, 3)

    def test_helpers(self):
        self.assertEqual(learnlib.safe_filename('I/O: "fast" [path]?'), "I-O - fast path")
        self.assertEqual(learnlib.slugify("C++ Templates"), "c-plus-plus-templates")
        self.assertTrue(learnlib.key_variants("B-tree indexes") & learnlib.key_variants("B-tree index"))
        fm, probs = learnlib.parse_frontmatter('aliases: []\ntags:\n  - learn/x\nsources: ["a b.md", c.md]\ndepth: 2')
        self.assertEqual((fm["aliases"], fm["tags"], fm["sources"], fm["depth"], probs), ([], ["learn/x"], ["a b.md", "c.md"], 2, []))
        links = learnlib.parse_wikilinks("x [[a/b|B]] `[[not/a|link]]`\n```\n[[also/not]]\n```\n| [[t/c\\|C]] |")
        self.assertEqual([l["target"] for l in links], ["a/b", "t/c"])
        self.assertEqual(learnlib.find_cycle({"a": ["b"], "b": ["c"], "c": ["a"]}), ["a", "b", "c", "a"])
        import merge_concepts as mc
        self.assertTrue(mc.name_keys("Tuple Identifier (TID)") & learnlib.key_variants("Tuple Identifier"))
        self.assertTrue(mc.name_keys("Write-Ahead Log (WAL)") & learnlib.key_variants("WAL"))
        self.assertFalse(mc.name_keys("Model (MVC)") & learnlib.key_variants("Model"))


if __name__ == "__main__":
    unittest.main()
