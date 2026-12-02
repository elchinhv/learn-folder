#!/usr/bin/env python3
"""Stage 1 of learn-folder: inventory a source folder.

Lists every file under the source with its path, type, size and sha256, and sorts
it into readable, unreadable (video, audio, archives, binaries ...) or skipped
(VCS/cache folders, OS junk, lockfiles, likely secrets, empty files). Formats the
Read tool can't open directly (docx, pptx, xlsx, odt/odp/ods, epub, ipynb, html,
rtf, non-UTF-8 text, and PDFs when `pdftotext` is installed) are converted to UTF-8
text under .learn/text/. Readable files that are new or changed since they were
last extracted are split into batches for the extractor subagents.

Writes <vault>/<name>/.learn/{manifest.json, changes.json, batches.json}.

Exit status: 0 ok · 2 bad arguments · 3 the subject folder exists but was not
made by learn-folder · 4 the subject was built from a different source folder.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from learnlib import (SCHEMA, STATE_DIRNAME, die, load_json, now_iso, save_json,  # noqa: E402
                      sha256_file, subject_slug, write_text)

# ------------------------------------------------------------------ classification

TEXT_KIND = {}
for _kind, _exts in {
    "markdown": ".md .markdown .mdx",
    "text": ".txt .text .rst .adoc .asciidoc .org .tex .bib .log .nfo",
    "transcript": ".srt .vtt .sbv",
    "data": ".csv .tsv .json .jsonl .ndjson .geojson .xml",
    "config": ".yaml .yml .toml .ini .cfg .conf .properties .env.example",
    "diagram": ".svg .mmd .mermaid .puml .plantuml .dot .gv .drawio .excalidraw .canvas",
    "code": (".py .pyi .js .mjs .cjs .ts .tsx .jsx .java .kt .kts .scala .go .rs .c .h .cc .cpp"
             " .cxx .hpp .hh .cs .fs .swift .m .mm .rb .php .pl .pm .lua .r .jl .dart .ex .exs"
             " .erl .hrl .clj .cljs .hs .ml .mli .elm .nim .zig .v .sv .vhd .sol .sh .bash .zsh"
             " .fish .ps1 .bat .cmd .sql .graphql .gql .proto .tf .hcl .vue .svelte .astro"
             " .gradle .groovy .cmake .mk .asm .s .css .scss .sass .less"),
}.items():
    for _e in _exts.split():
        TEXT_KIND[_e] = _kind

TEXT_NAME_KIND = {
    "makefile": "code", "dockerfile": "code", "containerfile": "code", "jenkinsfile": "code",
    "vagrantfile": "code", "gemfile": "code", "rakefile": "code", "procfile": "config",
    "license": "text", "licence": "text", "copying": "text", "notice": "text", "readme": "text",
    "changelog": "text", "authors": "text", "contributing": "text", ".gitignore": "config",
    ".gitattributes": "config", ".editorconfig": "config", ".dockerignore": "config",
}

CONVERT_KIND = {
    ".docx": "document", ".odt": "document", ".rtf": "document",
    ".pptx": "slides", ".odp": "slides",
    ".xlsx": "spreadsheet", ".ods": "spreadsheet",
    ".epub": "ebook", ".ipynb": "notebook",
    ".html": "web", ".htm": "web", ".xhtml": "web",
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}

UNREADABLE = [
    ("video", ".mp4 .mov .avi .mkv .webm .m4v .wmv .flv .mpg .mpeg .3gp .ogv",
     "video: not transcribed. Add a transcript (.txt, .srt or .vtt) next to it to include its content"),
    ("audio", ".mp3 .wav .flac .m4a .aac .ogg .oga .opus .wma .aiff .aif .mid .midi",
     "audio: not transcribed. Add a transcript next to it to include its content"),
    ("archive", ".zip .tar .gz .tgz .bz2 .tbz2 .xz .txz .7z .rar .zst .lz .lzma .cab .iso .dmg"
     " .jar .war .whl .egg .apk .deb .rpm",
     "archive: contents not unpacked. Extract it into the folder to include them"),
    ("legacy-office", ".doc .ppt .xls .pages .key .numbers .wpd .pub .vsd",
     "legacy or proprietary office format. Save it as .docx/.pptx/.xlsx or PDF to include it"),
    ("unsupported-image", ".bmp .tif .tiff .heic .heif .ico .icns .psd .xcf .raw .cr2 .nef .arw .dng"
     " .ai .eps .sketch .fig .avif .jxl",
     "image format the reader can't open. Export it as PNG or JPEG to include it"),
    ("font", ".ttf .otf .woff .woff2 .eot", "font file: no teachable content"),
    ("binary-data", ".sqlite .sqlite3 .db .mdb .accdb .parquet .feather .arrow .avro .orc .h5 .hdf5"
     " .npy .npz .pkl .pickle .rds .rdata .sav .dta .mat",
     "binary data file. Export a sample as CSV to include it"),
    ("binary", ".exe .dll .so .dylib .o .a .lib .class .pyc .pyo .wasm .bin .dat .elf .msi .node",
     "compiled binary: no readable content"),
]
UNREADABLE_BY_EXT = {e: (kind, reason) for kind, exts, reason in UNREADABLE for e in exts.split()}

NOISE_DIRS = {
    ".git": "version-control metadata", ".hg": "version-control metadata",
    ".svn": "version-control metadata", ".bzr": "version-control metadata",
    "node_modules": "installed dependencies", "bower_components": "installed dependencies",
    "__pycache__": "bytecode cache", ".mypy_cache": "tool cache", ".pytest_cache": "tool cache",
    ".ruff_cache": "tool cache", ".tox": "tool cache", ".nox": "tool cache", ".cache": "cache",
    ".gradle": "build cache", ".next": "build output", ".nuxt": "build output",
    ".parcel-cache": "build cache", ".turbo": "build cache", ".terraform": "tool cache",
    ".ipynb_checkpoints": "notebook autosaves", ".idea": "IDE settings", ".vscode": "editor settings",
    ".obsidian": "Obsidian vault settings", ".trash": "Obsidian trash", STATE_DIRNAME: "learn-folder state",
}
JUNK_FILES = {".ds_store", "thumbs.db", "desktop.ini", ".localized", "icon\r"}
LOCK_FILES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
    "cargo.lock", "poetry.lock", "pipfile.lock", "composer.lock", "gemfile.lock", "go.sum",
    "uv.lock", "pdm.lock", "mix.lock", "flake.lock", "packages.lock.json", "podfile.lock",
}
GENERATED_SUFFIXES = (".min.js", ".min.css", ".map")
SECRET_NAMES = {".npmrc", ".pypirc", ".netrc", ".pgpass", ".git-credentials", "credentials",
                "credentials.json", "secrets.json", "secrets.yaml", "secrets.yml",
                "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
SECRET_EXTS = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx"}
SAFE_ENV_SUFFIXES = (".example", ".sample", ".template", ".dist")

SAMPLE_OVER_CHARS = 200_000      # data files bigger than this are sampled, not read in full
SAMPLE_LINES = 300
PDF_PAGES_PER_ITEM = 20          # the Read tool reads at most 20 PDF pages per call
PDF_CHARS_PER_PAGE = 3_000       # size estimate for PDFs read as pages
IMAGE_CHARS = 4_000              # size estimate for one image
MAX_ZIP_MEMBER = 64 * 1024 * 1024


def secret_reason(lname: str, ext: str) -> str | None:
    if lname == ".env" or (lname.startswith(".env.") and not lname.endswith(SAFE_ENV_SUFFIXES)):
        return "environment file; may contain secrets, so it is not read"
    if lname in SECRET_NAMES or ext in SECRET_EXTS:
        return "may contain credentials or private keys, so it is not read"
    return None


def sniff_text(path: Path) -> tuple[bool, str | None]:
    """(is_text, encoding to convert from). encoding None = UTF-8 the Read tool can open."""
    with path.open("rb") as fh:
        head = fh.read(65536)
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True, "utf-16"
    if head.startswith(b"\xef\xbb\xbf"):
        return True, None
    if b"\x00" in head:
        return False, None
    try:
        head.decode("utf-8")
        return True, None
    except UnicodeDecodeError as exc:
        if exc.start >= len(head) - 4:
            return True, None
    printable = sum(1 for b in head if b >= 32 or b in (9, 10, 13))
    if printable / max(1, len(head)) > 0.95:
        return True, "cp1252"
    return False, None


def count_lines(path: Path) -> int:
    n, last = 0, b"\n"
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            n += chunk.count(b"\n")
            last = chunk[-1:]
    return n + (0 if last == b"\n" else 1)


def classify(full: Path, include_all: bool) -> dict:
    lname, ext = full.name.lower(), full.suffix.lower()
    if lname.endswith(".env.example"):
        ext = ".env.example"
    entry: dict = {"ext": ext}
    if full.is_symlink():
        entry.update(status="skipped", kind="symlink", reason="symbolic link (not followed)")
        return entry
    try:
        entry["size"] = full.stat().st_size
        digest, mode = sha256_file(full)
    except OSError as exc:
        entry.update(status="unreadable", kind="unknown", reason=f"cannot read: {exc.strerror or exc}")
        return entry
    entry["sha256"] = digest
    if mode != "full":
        entry["hash_mode"] = mode

    if not include_all:
        if lname in JUNK_FILES or lname.startswith("~$") or lname.endswith((".swp", ".swo", "~")):
            entry.update(status="skipped", kind="junk", reason="OS or editor metadata file")
            return entry
        if lname in LOCK_FILES or lname.endswith(GENERATED_SUFFIXES):
            entry.update(status="skipped", kind="generated", reason="generated file (lockfile, minified bundle or source map)")
            return entry
        why = secret_reason(lname, ext)
        if why:
            entry.update(status="skipped", kind="secret", reason=why)
            return entry
    if entry["size"] == 0:
        entry.update(status="skipped", kind="empty", reason="empty file")
        return entry
    if ext in UNREADABLE_BY_EXT:
        kind, reason = UNREADABLE_BY_EXT[ext]
        entry.update(status="unreadable", kind=kind, reason=reason)
        return entry
    if ext in IMAGE_EXTS:
        entry.update(status="readable", kind="image", via="image", read_path=str(full))
        return entry
    if ext == ".pdf":
        entry.update(status="readable", kind="pdf", via="pdf", read_path=str(full))
        return entry
    if ext in CONVERT_KIND:
        entry.update(status="readable", kind=CONVERT_KIND[ext], via="converted")
        return entry

    is_text, encoding = sniff_text(full)
    if not is_text:
        entry.update(status="unreadable", kind="binary", reason="binary file of unknown format")
        return entry
    kind = TEXT_KIND.get(ext) or TEXT_NAME_KIND.get(lname) or TEXT_NAME_KIND.get(full.stem.lower()) or "text"
    lines = count_lines(full)
    long_lines = entry["size"] > 100_000 and entry["size"] / max(1, lines) > 2_000
    if long_lines and ext in (".json", ".geojson"):
        entry.update(status="readable", kind=kind, via="converted", convert="json")
        return entry
    if long_lines and not include_all:
        entry.update(status="skipped", kind="generated", reason="minified or single-line file (no readable structure)")
        return entry
    if encoding:
        entry.update(status="readable", kind=kind, via="converted", convert="recode", encoding=encoding)
        return entry
    entry.update(status="readable", kind=kind, via="text", read_path=str(full), lines=lines,
                 chars=entry["size"])
    return entry


# --------------------------------------------------------------------- conversion

class ConversionError(Exception):
    pass


def _zip_read(z: zipfile.ZipFile, name: str) -> bytes:
    info = z.getinfo(name)
    if info.file_size > MAX_ZIP_MEMBER:
        raise ConversionError(f"{name} is too large to unpack ({info.file_size} bytes)")
    return z.read(name)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _HTMLText(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "header", "footer", "main", "aside", "nav", "ul",
             "ol", "table", "thead", "tbody", "tfoot", "blockquote", "dl", "dt", "dd", "figure",
             "figcaption", "br", "hr", "form", "fieldset", "details", "summary", "caption", "body"}
    SKIP = {"script", "style", "noscript", "template", "svg", "math", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.pre = 0
        self.title = ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
            return
        if tag in self.SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag == "tr":
            self.out.append("\n|")
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag == "pre":
            self.pre += 1
            self.out.append("\n```\n")
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self.out.append(f"[image: {alt}]")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
            return
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("td", "th"):
            self.out.append(" |")
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
            self.out.append("\n```\n")
        elif re.fullmatch(r"h[1-6]", tag) or tag in self.BLOCK or tag == "li":
            self.out.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
            return
        if self.skip:
            return
        self.out.append(data if self.pre else re.sub(r"\s+", " ", data))

    def text(self) -> str:
        lines, fence = [], False
        for line in "".join(self.out).split("\n"):
            if line.strip() == "```":
                fence = not fence
                lines.append("```")
                continue
            lines.append(line.rstrip() if fence else line.strip())
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
        title = " ".join(self.title.split())
        return (f"Title: {title}\n\n" if title else "") + text


def html_to_text(html: str) -> str:
    parser = _HTMLText()
    parser.feed(html)
    parser.close()
    return parser.text()


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", errors="replace")


def convert_docx(path: Path) -> str:
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(_zip_read(z, "word/document.xml"))

    def para_text(p) -> str:
        parts = []
        for el in p.iter():
            t = _local(el.tag)
            if t == "t":
                parts.append(el.text or "")
            elif t == "tab":
                parts.append("\t")
            elif t in ("br", "cr"):
                parts.append("\n")
        return "".join(parts).strip()

    out = []
    body = root.find(f"{W}body")
    for el in (body if body is not None else []):
        tag = _local(el.tag)
        if tag == "p":
            text = para_text(el)
            if not text:
                out.append("")
                continue
            style = el.find(f"{W}pPr/{W}pStyle")
            val = (style.get(f"{W}val") or "") if style is not None else ""
            m = re.match(r"(?i)heading\s*(\d)", val)
            if m:
                out.append("#" * min(6, int(m.group(1))) + " " + text)
            elif val.lower() == "title":
                out.append("# " + text)
            elif el.find(f"{W}pPr/{W}numPr") is not None or "list" in val.lower():
                out.append("- " + text)
            else:
                out.append(text)
        elif tag == "tbl":
            out.append("")
            for tr in el.iter(f"{W}tr"):
                cells = [" ".join(para_text(p) for p in tc.iter(f"{W}p")).strip() for tc in tr.iter(f"{W}tc")]
                out.append("| " + " | ".join(cells) + " |")
            out.append("")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _rels(z: zipfile.ZipFile, rels_path: str) -> dict[str, tuple[str, str]]:
    try:
        root = ET.fromstring(_zip_read(z, rels_path))
    except KeyError:
        return {}
    return {r.get("Id"): (r.get("Type", ""), r.get("Target", "")) for r in root}


def _join_zip_path(base_dir: str, target: str) -> str:
    parts = [p for p in (base_dir + "/" + target).split("/") if p and p != "."]
    out: list[str] = []
    for p in parts:
        if p == "..":
            if out:
                out.pop()
        else:
            out.append(p)
    return "/".join(out)


def convert_pptx(path: Path) -> str:
    A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        order: list[str] = []
        try:
            pres = ET.fromstring(_zip_read(z, "ppt/presentation.xml"))
            rels = _rels(z, "ppt/_rels/presentation.xml.rels")
            for sld in pres.iter():
                if _local(sld.tag) == "sldId":
                    rid = next((v for k, v in sld.attrib.items() if _local(k) == "id" and k.startswith("{")), None)
                    if rid and rid in rels:
                        order.append(_join_zip_path("ppt", rels[rid][1]))
        except KeyError:
            pass
        if not order:
            order = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                           key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        out = []
        for i, slide in enumerate(order, 1):
            if slide not in names:
                continue
            out.append(f"=== Slide {i} ===")
            root = ET.fromstring(_zip_read(z, slide))
            for p in root.iter(f"{A}p"):
                text = "".join(t.text or "" for t in p.iter(f"{A}t")).strip()
                if text:
                    out.append(text)
            slide_dir, slide_file = slide.rsplit("/", 1)
            for typ, target in _rels(z, f"{slide_dir}/_rels/{slide_file}.rels").values():
                if typ.endswith("/notesSlide"):
                    notes_path = _join_zip_path(slide_dir, target)
                    if notes_path in names:
                        nroot = ET.fromstring(_zip_read(z, notes_path))
                        notes = [
                            "".join(t.text or "" for t in p.iter(f"{A}t")).strip()
                            for p in nroot.iter(f"{A}p")
                        ]
                        notes = [n for n in notes if n and not re.fullmatch(r"\d+", n)]
                        if notes:
                            out.append("Speaker notes: " + " ".join(notes))
            out.append("")
    return "\n".join(out).strip()


def convert_xlsx(path: Path, max_rows: int = 500) -> str:
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(_zip_read(z, "xl/sharedStrings.xml")):
                shared.append("".join(t.text or "" for t in si.iter() if _local(t.tag) == "t"))
        wb = ET.fromstring(_zip_read(z, "xl/workbook.xml"))
        rels = _rels(z, "xl/_rels/workbook.xml.rels")
        out = []
        for sheet in wb.iter():
            if _local(sheet.tag) != "sheet":
                continue
            rid = next((v for k, v in sheet.attrib.items() if _local(k) == "id" and k.startswith("{")), None)
            target = rels.get(rid, ("", ""))[1]
            sheet_path = target.lstrip("/") if target.startswith("/") else _join_zip_path("xl", target)
            if sheet_path not in names:
                continue
            out.append(f"=== Sheet: {sheet.get('name')} ===")
            rows = 0
            for row in ET.fromstring(_zip_read(z, sheet_path)).iter():
                if _local(row.tag) != "row":
                    continue
                vals = []
                for c in row:
                    if _local(c.tag) != "c":
                        continue
                    t = c.get("t")
                    v = next((x.text for x in c if _local(x.tag) == "v"), None)
                    if t == "s" and v is not None and v.isdigit() and int(v) < len(shared):
                        vals.append(shared[int(v)])
                    elif t == "inlineStr":
                        vals.append("".join(x.text or "" for x in c.iter() if _local(x.tag) == "t"))
                    else:
                        vals.append(v or "")
                if any(vals):
                    out.append(" | ".join(vals))
                    rows += 1
                    if rows >= max_rows:
                        out.append(f"[... more rows not shown; first {max_rows} rows only]")
                        break
            out.append("")
    return "\n".join(out).strip()


def convert_odf(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(_zip_read(z, "content.xml"))
    out, slide = [], 0
    for el in root.iter():
        tag = _local(el.tag)
        if tag == "page":
            slide += 1
            out.append(f"\n=== Slide {slide} ===")
        elif tag == "h":
            level = next((int(v) for k, v in el.attrib.items() if _local(k) == "outline-level" and v.isdigit()), 1)
            out.append("#" * min(6, level) + " " + "".join(el.itertext()).strip())
        elif tag == "p":
            text = "".join(el.itertext()).strip()
            if text:
                out.append(text)
    return "\n".join(out).strip()


def convert_epub(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        spine: list[str] = []
        try:
            container = ET.fromstring(_zip_read(z, "META-INF/container.xml"))
            opf_path = next(el.get("full-path") for el in container.iter() if _local(el.tag) == "rootfile")
            opf = ET.fromstring(_zip_read(z, opf_path))
            base = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""
            manifest = {el.get("id"): el.get("href") for el in opf.iter() if _local(el.tag) == "item"}
            for el in opf.iter():
                if _local(el.tag) == "itemref" and el.get("idref") in manifest:
                    spine.append(_join_zip_path(base, manifest[el.get("idref")]))
        except (KeyError, StopIteration, ET.ParseError):
            pass
        if not spine:
            spine = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))
        out = []
        for i, name in enumerate(spine, 1):
            if name in names:
                out.append(f"=== Section {i}: {name} ===")
                out.append(html_to_text(_decode(_zip_read(z, name))))
                out.append("")
    return "\n".join(out).strip()


def convert_ipynb(path: Path) -> str:
    nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    cells = nb.get("cells") or (nb.get("worksheets") or [{}])[0].get("cells", [])
    lang = ((nb.get("metadata") or {}).get("kernelspec") or {}).get("language") or "python"
    out = []
    for i, cell in enumerate(cells, 1):
        src = cell.get("source", "")
        src = "".join(src) if isinstance(src, list) else str(src)
        kind = cell.get("cell_type", "code")
        out.append(f"--- cell {i} ({kind}) ---")
        if kind == "code":
            out.append(f"```{lang}\n{src.rstrip()}\n```")
            for o in cell.get("outputs", []) or []:
                text = o.get("text") or (o.get("data") or {}).get("text/plain")
                if isinstance(text, list):
                    text = "".join(text)
                if text:
                    text = text.rstrip()
                    if len(text) > 2000:
                        text = text[:2000] + "\n[... output truncated]"
                    out.append("Output:\n```\n" + text + "\n```")
                elif "image/png" in (o.get("data") or {}):
                    out.append("[image output not shown]")
        else:
            out.append(src.rstrip())
        out.append("")
    return "\n".join(out).strip()


def convert_rtf(path: Path) -> str:
    s = path.read_bytes().decode("latin-1")
    for dest in ("fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer"):
        while True:
            i = s.find("{\\" + dest)
            if i < 0:
                break
            depth, j = 0, i
            while j < len(s):
                if s[j] == "{" and (j == 0 or s[j - 1] != "\\"):
                    depth += 1
                elif s[j] == "}" and s[j - 1] != "\\":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            s = s[:i] + s[j + 1:]
    s = re.sub(r"\{\\\*[^{}]*\}", "", s)
    s = re.sub(r"\\(par|line)\b ?", "\n", s)
    s = re.sub(r"\\tab\b ?", "\t", s)
    s = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("cp1252", "replace"), s)
    s = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) % 65536), s)
    s = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", s)
    s = re.sub(r"\\([{}\\])", r"\1", s).replace("{", "").replace("}", "")
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def pdf_page_count(path: Path) -> int:
    exe = shutil.which("pdfinfo")
    if exe:
        try:
            r = subprocess.run([exe, str(path)], capture_output=True, timeout=60)
            m = re.search(rb"^Pages:\s+(\d+)", r.stdout, re.M)
            if m:
                return int(m.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
    data = path.read_bytes()
    return max(1, len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", data)))


def convert_pdf(path: Path) -> tuple[str, int] | None:
    """Text with '=== Page N ===' markers, or None if pdftotext is missing or the PDF is a scan."""
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    pages = r.stdout.decode("utf-8", "replace").split("\f")
    if pages and not pages[-1].strip():
        pages = pages[:-1]
    if not pages:
        return None
    chars = sum(len(p.strip()) for p in pages)
    if chars / len(pages) < 80:          # little or no text layer: let Claude look at the pages
        return None
    out = []
    for i, p in enumerate(pages, 1):
        out.append(f"=== Page {i} ===")
        out.append(p.rstrip())
    return "\n".join(out) + "\n", len(pages)


def convert_file(full: Path, entry: dict) -> str:
    ext = entry["ext"]
    if entry.get("convert") == "json":
        return json.dumps(json.loads(full.read_text(encoding="utf-8", errors="replace")), indent=2, ensure_ascii=False)
    if entry.get("convert") == "recode":
        return _decode(full.read_bytes())
    if ext == ".docx":
        return convert_docx(full)
    if ext == ".pptx":
        return convert_pptx(full)
    if ext == ".xlsx":
        return convert_xlsx(full)
    if ext in (".odt", ".odp", ".ods"):
        return convert_odf(full)
    if ext == ".epub":
        return convert_epub(full)
    if ext == ".ipynb":
        return convert_ipynb(full)
    if ext in (".html", ".htm", ".xhtml"):
        return html_to_text(_decode(full.read_bytes()))
    if ext == ".rtf":
        return convert_rtf(full)
    raise ConversionError(f"no converter for {ext}")


# ----------------------------------------------------------------------- batching

def _chunk_bounds(read_path: str, total_lines: int, n_chunks: int) -> list[tuple[int, int]]:
    """Split a text file into n_chunks line ranges, nudging cuts to headings or blank lines."""
    try:
        lines = Path(read_path).read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        lines = []
    per = math.ceil(total_lines / n_chunks)
    cuts = [1]
    for k in range(1, n_chunks):
        target = k * per + 1
        best = target
        for delta in range(0, 60):
            for cand in (target - delta, target + delta):
                if 1 < cand <= len(lines) and (lines[cand - 1].startswith("#") or not lines[cand - 2].strip()):
                    best = cand
                    break
            else:
                continue
            break
        if best > cuts[-1]:
            cuts.append(best)
    bounds = []
    for i, start in enumerate(cuts):
        end = (cuts[i + 1] - 1) if i + 1 < len(cuts) else total_lines
        if start <= end:
            bounds.append((start, end))
    return bounds


def plan_batches(pending: list[tuple[str, dict]], batch_chars: int, batch_files: int) -> list[dict]:
    items = []
    for rel, e in pending:
        base = {"file": rel, "read": e["read_path"], "via": e["via"], "kind": e["kind"]}
        if e["via"] in ("text", "converted"):
            lines, chars = e.get("lines", 1), e.get("chars", e.get("size", 0))
            if e["kind"] == "data" and chars > SAMPLE_OVER_CHARS:
                end = min(lines, SAMPLE_LINES)
                items.append({**base, "lines": [1, end], "sample": True,
                              "est_chars": int(chars * end / max(1, lines))})
            elif chars > batch_chars and lines > 1:
                n = math.ceil(chars / (batch_chars * 0.8))
                for a, b in _chunk_bounds(e["read_path"], lines, n):
                    items.append({**base, "lines": [a, b], "est_chars": int(chars * (b - a + 1) / lines)})
            else:
                items.append({**base, "est_chars": chars})
        elif e["via"] == "pdf":
            pages = e.get("pages") or 1
            for a in range(1, pages + 1, PDF_PAGES_PER_ITEM):
                b = min(pages, a + PDF_PAGES_PER_ITEM - 1)
                items.append({**base, "pages": [a, b], "est_chars": (b - a + 1) * PDF_CHARS_PER_PAGE})
        elif e["via"] == "image":
            items.append({**base, "est_chars": IMAGE_CHARS})

    batches: list[list[dict]] = []
    cur: list[dict] = []
    size = 0
    for it in items:
        files = {x["file"] for x in cur} | {it["file"]}
        if cur and (size + it["est_chars"] > batch_chars or len(files) > batch_files):
            batches.append(cur)
            cur, size = [], 0
        cur.append(it)
        size += it["est_chars"]
    if cur:
        batches.append(cur)
    return [{"id": f"batch-{i:03d}", "est_chars": sum(x["est_chars"] for x in b), "items": b}
            for i, b in enumerate(batches, 1)]


# --------------------------------------------------------------------------- main

def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", required=True, help="Obsidian vault root (contains .obsidian/)")
    ap.add_argument("--source", required=True, help="folder to learn from")
    ap.add_argument("--name", help="subject name (default: derived from the source folder name)")
    ap.add_argument("--batch-chars", type=int, default=60_000, help="target text size per extraction batch")
    ap.add_argument("--batch-files", type=int, default=12, help="max files per extraction batch")
    ap.add_argument("--include-all", action="store_true",
                    help="also read VCS/cache folders, OS junk, lockfiles, minified files and likely-secret files")
    args = ap.parse_args()

    vault = Path(args.vault).expanduser().resolve()
    source = Path(args.source).expanduser().resolve()
    if not vault.is_dir():
        die(f"vault folder not found: {vault}")
    if not (vault / ".obsidian").is_dir():
        die(f"{vault} has no .obsidian/ folder; run this inside an Obsidian vault")
    if not source.is_dir():
        die(f"source folder not found: {source}")
    name = subject_slug(args.name or source.name)
    subject_dir = vault / name
    state = subject_dir / STATE_DIRNAME
    if _is_within(source, subject_dir):
        die(f"the source {source} is inside the output folder {subject_dir}")

    prev = load_json(state / "manifest.json")
    if subject_dir.exists() and not state.is_dir():
        if any(p.name.lower() not in JUNK_FILES for p in subject_dir.iterdir()):
            die(f"{subject_dir} already exists and was not created by learn-folder. "
                f"Pick another name so your existing notes are left alone.", 3)
    if prev and Path(prev.get("source_root", "")) != source:
        die(f"subject '{name}' was built from {prev.get('source_root')}, not {source}. "
            f"Use that source again to update it, or pick another name.", 4)

    excluded = {subject_dir.resolve()}
    files: dict[str, dict] = {}
    skipped_dirs: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        d = Path(dirpath)
        keep = []
        for dn in sorted(dirnames):
            full = d / dn
            rel = full.relative_to(source).as_posix()
            if full.is_symlink():
                skipped_dirs.append({"path": rel, "reason": "symbolic link (not followed)"})
            elif full.resolve() in excluded:
                skipped_dirs.append({"path": rel, "reason": "learn-folder output folder"})
            elif not args.include_all and dn in NOISE_DIRS:
                skipped_dirs.append({"path": rel, "reason": NOISE_DIRS[dn]})
            elif not args.include_all and (full / "pyvenv.cfg").exists():
                skipped_dirs.append({"path": rel, "reason": "Python virtual environment"})
            elif not args.include_all and (full / "CACHEDIR.TAG").exists():
                skipped_dirs.append({"path": rel, "reason": "cache or build folder (CACHEDIR.TAG)"})
            else:
                keep.append(dn)
        dirnames[:] = keep
        for fn in sorted(filenames):
            full = d / fn
            files[full.relative_to(source).as_posix()] = classify(full, args.include_all)

    # Conversions, reusing last run's output when the file is unchanged.
    text_dir = state / "text"
    prev_files = (prev or {}).get("files", {})
    wanted_text: set[Path] = set()
    for rel, e in sorted(files.items()):
        if e["status"] != "readable" or e["via"] not in ("converted", "pdf"):
            continue
        full = source / rel
        out = text_dir / (rel + ".txt")
        old = prev_files.get(rel)
        if (old and old.get("sha256") == e["sha256"] and old.get("read_path") == str(out)
                and out.exists() and old.get("status") == "readable"):
            e.update({k: old[k] for k in ("via", "read_path", "lines", "chars", "pages") if k in old})
            wanted_text.add(out)
            continue
        if e["kind"] == "pdf":
            e["pages"] = pdf_page_count(full)
            converted = convert_pdf(full)
            if converted is None:
                e.update(via="pdf", read_path=str(full))
                continue
            text, e["pages"] = converted
        else:
            try:
                text = convert_file(full, e)
            except (ConversionError, zipfile.BadZipFile, KeyError, ET.ParseError, ValueError, OSError) as exc:
                e.update(status="unreadable", reason=f"could not parse this {e['kind']} file ({exc.__class__.__name__}: {exc})")
                e.pop("via", None)
                continue
        if not text.strip():
            e.update(status="unreadable", reason="no extractable text (images only, or an empty document)")
            e.pop("via", None)
            continue
        write_text(out, text if text.endswith("\n") else text + "\n")
        wanted_text.add(out)
        e.update(via="converted", read_path=str(out), lines=text.count("\n") + (0 if text.endswith("\n") else 1),
                 chars=len(text))
    if text_dir.exists():
        for p in sorted(text_dir.rglob("*"), reverse=True):
            if p.is_file() and p not in wanted_text:
                p.unlink()
            elif p.is_dir() and not any(p.iterdir()):
                p.rmdir()

    # What needs (re-)extraction?
    catalog = load_json(state / "concepts.json") or {}
    extracted = catalog.get("extracted", {})
    readable = {r: e for r, e in files.items() if e["status"] == "readable"}
    new = sorted(r for r in readable if r not in extracted)
    changed = sorted(r for r in readable if r in extracted and extracted[r] != readable[r]["sha256"])
    deleted = sorted(r for r in extracted if r not in readable)
    pending = [(r, readable[r]) for r in sorted(new + changed)]
    batches = plan_batches(pending, args.batch_chars, args.batch_files)
    # On re-runs, tell extractors which names the catalog already uses for a changed file,
    # so unchanged ideas keep their ids and the outline doesn't change needlessly.
    changed_set, known_by_file = set(changed), {}
    for c in catalog.get("concepts", {}).values():
        if c.get("origin") == "structure":
            continue
        for s in c.get("sources", []):
            if s.get("file") in changed_set and c["name"] not in known_by_file.setdefault(s["file"], []):
                known_by_file[s["file"]].append(c["name"])
    for b in batches:
        for it in b["items"]:
            if it["file"] in known_by_file:
                it["known_concepts"] = sorted(known_by_file[it["file"]])

    counts = {s: sum(1 for e in files.values() if e["status"] == s) for s in ("readable", "unreadable", "skipped")}
    counts["total"] = len(files)
    manifest = {
        "schema": SCHEMA, "generated": now_iso(), "vault": str(vault), "subject": name,
        "subject_dir": str(subject_dir), "source_root": str(source),
        "options": {"batch_chars": args.batch_chars, "batch_files": args.batch_files, "include_all": args.include_all},
        "counts": counts, "files": files, "skipped_dirs": skipped_dirs,
    }
    changes = {"mode": "update" if catalog else "first-run", "new": new, "changed": changed,
               "deleted": deleted, "unchanged": len(readable) - len(new) - len(changed)}

    state.mkdir(parents=True, exist_ok=True)
    save_json(state / "manifest.json", manifest)
    save_json(state / "changes.json", changes)
    batches_doc = {"schema": SCHEMA, "batches": batches}
    old_batches = load_json(state / "batches.json")
    strip = lambda doc: [[{k: v for k, v in it.items() if k != "est_chars"} for it in b["items"]] for b in (doc or {}).get("batches", [])]  # noqa: E731
    if strip(old_batches) != strip(batches_doc):
        extract_dir = state / "extract"
        if extract_dir.exists():
            for p in extract_dir.glob("*.json"):
                p.unlink()
    save_json(state / "batches.json", batches_doc)

    # Report
    by_kind: dict[str, int] = {}
    for e in readable.values():
        by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
    print(f"learn-folder inventory: subject '{name}'")
    print(f"  source:  {source}")
    print(f"  output:  {subject_dir}  (state in {STATE_DIRNAME}/)")
    print(f"  files:   {counts['total']} total · {counts['readable']} readable · "
          f"{counts['unreadable']} unreadable · {counts['skipped']} skipped")
    if by_kind:
        print("  readable by kind: " + ", ".join(f"{k} {v}" for k, v in sorted(by_kind.items())))
    for status in ("unreadable", "skipped"):
        rows = [(r, e) for r, e in files.items() if e["status"] == status]
        for r, e in rows[:15]:
            print(f"  {status}: {r} ({e.get('reason')})")
        if len(rows) > 15:
            print(f"  ... {len(rows) - 15} more {status} files (see manifest.json)")
    if skipped_dirs:
        print("  skipped folders: " + ", ".join(f"{d['path']}/ ({d['reason']})" for d in skipped_dirs[:10])
              + (" ..." if len(skipped_dirs) > 10 else ""))
    print(f"  mode:    {changes['mode']} · {len(new)} new, {len(changed)} changed, {len(deleted)} deleted, "
          f"{changes['unchanged']} unchanged since last extraction")
    print(f"  batches: {len(batches)} to extract (≈{sum(b['est_chars'] for b in batches):,} chars) -> {STATE_DIRNAME}/batches.json")
    if not batches and not deleted:
        print("  nothing to extract: the concept catalog is up to date with the source")


if __name__ == "__main__":
    main()
