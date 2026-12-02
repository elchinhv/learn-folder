"""Shared helpers for the learn-folder scripts.

Standard library only. inventory.py, merge_concepts.py, plan.py and validate.py
import this module from the same directory.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = 1
STATE_DIRNAME = ".learn"
ROOT_ID = "_root"
DEFAULT_MAX_WORDS = 250
DEFAULT_MAX_CHILDREN = 7


# ----------------------------------------------------------------------------- io

def die(msg: str, code: int = 2):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_json(path, default: Any = None) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    try:
        with p.open(encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as exc:
        die(f"{p} is not valid JSON ({exc})")


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_json(path, data: Any) -> None:
    _atomic_write(Path(path), json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def write_text(path, text: str) -> None:
    _atomic_write(Path(path), text)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path, quick_over: int = 256 * 1024 * 1024) -> tuple[str, str]:
    """Return (hexdigest, mode). Files over `quick_over` bytes get a quick hash
    (size + first and last MiB) so huge videos don't stall the inventory."""
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha256()
    with p.open("rb") as fh:
        if size > quick_over:
            h.update(str(size).encode())
            h.update(fh.read(1 << 20))
            fh.seek(max(0, size - (1 << 20)))
            h.update(fh.read(1 << 20))
            return h.hexdigest(), "quick"
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest(), "full"


class Subject:
    """Paths for one subject folder: <vault>/<name>/ with state in <name>/.learn/."""

    def __init__(self, subject_dir):
        self.dir = Path(subject_dir).expanduser().resolve()
        self.name = self.dir.name
        self.vault = self.dir.parent
        self.state = self.dir / STATE_DIRNAME

    def p(self, *parts: str) -> Path:
        return self.state.joinpath(*parts)

    def require_state(self) -> None:
        if not self.state.is_dir():
            die(f"{self.state} not found — run inventory.py first", 2)


def subject_arg(path: str) -> Subject:
    subj = Subject(path)
    subj.require_state()
    return subj


# -------------------------------------------------------------------------- names

def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def subject_slug(name: str) -> str:
    """Folder name + tag segment for a subject: letters, digits, '-' and '_' only."""
    s = strip_accents(str(name)).strip()
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"[^\w\-]", "", s, flags=re.UNICODE)
    s = re.sub(r"-{2,}", "-", s).strip("-_")
    if not s:
        return "subject"
    if s.isdigit():
        return f"subject-{s}"
    return s


def slugify(text: str, max_len: int = 60) -> str:
    """Stable concept id from a name: 'C++ Templates' -> 'c-plus-plus-templates'."""
    s = str(text).replace("+", " plus ").replace("#", " sharp ").replace("&", " and ")
    s = strip_accents(s).lower()
    s = re.sub(r"[^\w]+", "-", s, flags=re.UNICODE).replace("_", "-")
    s = re.sub(r"-{2,}", "-", s).strip("-")
    if len(s) > max_len:
        s = s[:max_len].rstrip("-")
    if not s or s == "root":
        s = f"concept-{s}" if s else "concept"
    return s


def safe_filename(name: str, max_len: int = 80) -> str:
    """A file/folder name Obsidian accepts and can link to (no * \" \\ / < > : | ? # ^ [ ])."""
    s = unicodedata.normalize("NFC", str(name))
    s = s.replace("/", "-").replace("\\", "-").replace(":", " -")
    s = re.sub(r'[*"<>|?#^\[\]\x00-\x1f]', "", s)
    s = " ".join(s.split()).strip(" .")
    if len(s) > max_len:
        cut = s[:max_len].rsplit(" ", 1)[0]
        s = (cut if len(cut) > max_len // 2 else s[:max_len]).strip(" .")
    return s or "Untitled"


def _norm_words(name: str) -> list[str]:
    s = strip_accents(str(name)).casefold().replace("&", " and ")
    s = re.sub(r"[^\w+#]+", " ", s, flags=re.UNICODE).replace("_", " ")
    words = s.split()
    if len(words) > 1 and words[0] in ("the", "a", "an"):
        words = words[1:]
    return words


def key_variants(name: str) -> set[str]:
    """Normalized keys used to spot duplicate concepts ('Indexes' ~ 'index')."""
    words = _norm_words(name)
    if not words:
        return set()
    head, last = words[:-1], words[-1]
    forms = {last}
    if len(last) > 3 and last.endswith("s") and not last.endswith(("ss", "us", "is")):
        forms.add(last[:-1])
    if len(last) > 4 and last.endswith("es"):
        forms.add(last[:-2])
    if len(last) > 4 and last.endswith("ies"):
        forms.add(last[:-3] + "y")
    return {" ".join(head + [f]) for f in forms}


# -------------------------------------------------------------------- frontmatter

def split_frontmatter(text: str) -> tuple[str | None, str]:
    """Return (frontmatter_text or None, body)."""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].rstrip() in ("---", "..."):
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1:])
    return None, text


def _unquote(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        inner = s[1:-1]
        if s[0] == '"':
            return inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner.replace("''", "'")
    return s


def _scalar(s: str) -> Any:
    s = s.strip()
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s[0] in "\"'":
        return _unquote(s)
    s = re.sub(r"\s+#.*$", "", s)
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    return s


def _split_inline_list(s: str) -> list[Any]:
    items, buf, quote = [], [], None
    for ch in s:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == ",":
            items.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    items.append("".join(buf))
    return [_scalar(x) for x in items if x.strip()]


def parse_frontmatter(fm: str) -> tuple[dict, list[str]]:
    """Parse the YAML subset notes use: scalars, inline lists and block lists."""
    data: dict[str, Any] = {}
    problems: list[str] = []
    key = None
    for n, raw in enumerate(fm.split("\n"), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = re.match(r"^([A-Za-z_][\w\-]*):(?:[ \t]+(.*?))?[ \t]*$", raw)
        if m:
            key, val = m.group(1), (m.group(2) or "").strip()
            if val == "":
                data[key] = None
            elif val.startswith("[") and val.endswith("]"):
                data[key] = _split_inline_list(val[1:-1])
            else:
                data[key] = _scalar(val)
            continue
        m = re.match(r"^[ \t]+-[ \t]*(.*)$", raw) or re.match(r"^-[ \t]+(.*)$", raw)
        if m and key is not None:
            if data.get(key) is None:
                data[key] = []
            if not isinstance(data[key], list):
                problems.append(f"frontmatter line {n}: list item under non-list key '{key}'")
                continue
            data[key].append(_scalar(m.group(1)))
            continue
        problems.append(f"frontmatter line {n}: unsupported YAML: {raw.strip()[:60]}")
    return data, problems


def _yaml_str(s: str) -> str:
    plain_ok = (
        s
        and not re.search(r"[:#\[\]{},&*!|>'\"%@`]", s)
        and not re.match(r"^[\s\-?]", s)
        and not s.endswith(" ")
        and s.lower() not in ("true", "false", "null", "yes", "no", "on", "off", "~")
        and not re.fullmatch(r"[-+]?\d+(\.\d+)?", s)
    )
    if plain_ok:
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dump_frontmatter(fields: Iterable[tuple[str, Any]]) -> str:
    out = ["---"]
    for k, v in fields:
        if isinstance(v, (list, tuple)):
            if not v:
                out.append(f"{k}: []")
            else:
                out.append(f"{k}:")
                out.extend(f"  - {_yaml_str(str(x))}" for x in v)
        elif isinstance(v, bool):
            out.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, int):
            out.append(f"{k}: {v}")
        else:
            out.append(f"{k}: {_yaml_str(str(v))}")
    out.append("---")
    return "\n".join(out)


# ----------------------------------------------------------------------- markdown

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
WIKILINK_RE = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
MDLINK_RE = re.compile(r"(!?)\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
WORD_RE = re.compile(r"[^\W_](?:[\w'’.\-]*[^\W_])?", re.UNICODE)


def mask_code(md: str) -> str:
    """Blank out fenced code blocks and inline code (Obsidian doesn't parse links there)."""
    out, fence = [], None
    for line in md.split("\n"):
        s = line.lstrip()
        if fence is None and (s.startswith("```") or s.startswith("~~~")):
            fence = s[:3]
            out.append("")
            continue
        if fence is not None:
            if s.startswith(fence):
                fence = None
            out.append("")
            continue
        out.append(re.sub(r"`[^`\n]*`", lambda m: " " * len(m.group(0)), line))
    return "\n".join(out)


def parse_wikilinks(md: str) -> list[dict]:
    masked = mask_code(md)
    links = []
    for m in WIKILINK_RE.finditer(masked):
        parts = re.split(r"\\?\|", m.group(2), maxsplit=1)
        target = parts[0].rstrip("\\").strip()
        links.append({
            "embed": bool(m.group(1)),
            "raw": m.group(0),
            "target": re.split(r"[#^]", target, maxsplit=1)[0].strip(),
            "display": parts[1].strip() if len(parts) > 1 else None,
            "line": masked.count("\n", 0, m.start()) + 1,
        })
    return links


def parse_md_links(md: str) -> list[dict]:
    masked = mask_code(md)
    out = []
    for m in MDLINK_RE.finditer(masked):
        url = m.group(3)
        external = bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:", url)) or url.startswith("#")
        out.append({"embed": bool(m.group(1)), "url": url, "external": external,
                    "line": masked.count("\n", 0, m.start()) + 1})
    return out


def headings(body: str) -> list[tuple[int, str, int]]:
    """(level, title, line_index) for every heading outside code blocks."""
    raw_lines = body.split("\n")
    out = []
    for i, ml in enumerate(mask_code(body).split("\n")):
        if HEADING_RE.match(ml):
            m = HEADING_RE.match(raw_lines[i])
            if m:
                out.append((len(m.group(1)), m.group(2).strip(), i))
    return out


def find_section(body: str, pred) -> tuple[int, int] | None:
    """Line span [start, end) of the first section whose heading satisfies pred,
    including nested deeper headings."""
    hs = headings(body)
    total = len(body.split("\n"))
    for idx, (level, title, line) in enumerate(hs):
        if pred(title):
            for level2, _t, line2 in hs[idx + 1:]:
                if level2 <= level:
                    return line, line2
            return line, total
    return None


def drop_lines(body: str, span: tuple[int, int] | None) -> str:
    if not span:
        return body
    lines = body.split("\n")
    return "\n".join(lines[:span[0]] + lines[span[1]:])


def visible_text(md: str) -> str:
    md = re.sub(r"%%.*?%%", " ", md, flags=re.S)
    md = re.sub(r"<!--.*?-->", " ", md, flags=re.S)

    def _wl(m):
        parts = re.split(r"\\?\|", m.group(2), maxsplit=1)
        if len(parts) > 1:
            return parts[1]
        return re.split(r"[#^]", parts[0])[0].split("/")[-1]

    md = WIKILINK_RE.sub(_wl, md)
    md = re.sub(r"!?\[([^\]\n]*)\]\([^)\n]*\)", r"\1", md)
    md = re.sub(r"\[![\w-]+\][+-]?", " ", md)
    md = re.sub(r"</?[A-Za-z][^>\n]*>", " ", md)
    return md


def count_words(md: str) -> int:
    return len(WORD_RE.findall(visible_text(md)))


def norm_text(s: str) -> str:
    """Lower-case, accent-free, punctuation-free text padded with spaces, for term search."""
    s = strip_accents(s).casefold()
    s = re.sub(r"[\-_/’'`]+", " ", s)
    s = re.sub(r"[^\w+#]+", " ", s, flags=re.UNICODE)
    return " " + " ".join(s.split()) + " "


def term_variants(name: str, aliases: Iterable[str] = ()) -> set[str]:
    out: set[str] = set()
    for t in [name, *aliases]:
        if not t:
            continue
        base = re.sub(r"\s*\([^)]*\)\s*", " ", t).strip()
        for x in {t, base}:
            n = norm_text(x).strip()
            if not n:
                continue
            words = n.split()
            last = words[-1]
            forms = {last, last + "s", last + "es"}
            if len(last) > 2 and last.endswith("y"):
                forms.add(last[:-1] + "ies")
            if len(last) > 3 and last.endswith("s"):
                forms.add(last[:-1])
            if len(last) > 4 and last.endswith("es"):
                forms.add(last[:-2])
            if len(last) > 4 and last.endswith("ies"):
                forms.add(last[:-3] + "y")
            for f in forms:
                out.add(" ".join(words[:-1] + [f]))
    return out


def mentions(norm_body: str, variants: Iterable[str]) -> bool:
    return any(f" {v} " in norm_body for v in variants)


# ------------------------------------------------------------------------- graphs

def find_cycle(edges: dict[str, list[str]]) -> list[str] | None:
    """Return one cycle as a node list (first node repeated at the end), or None."""
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in edges}
    for targets in edges.values():
        for t in targets:
            color.setdefault(t, WHITE)
    stack_path: list[str] = []

    for start in list(color):
        if color[start] != WHITE:
            continue
        iters = [(start, iter(edges.get(start, [])))]
        color[start] = GREY
        stack_path.append(start)
        while iters:
            node, it = iters[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = BLACK
                stack_path.pop()
                iters.pop()
                continue
            if color.get(nxt, WHITE) == GREY:
                i = stack_path.index(nxt)
                return stack_path[i:] + [nxt]
            if color.get(nxt, WHITE) == WHITE:
                color[nxt] = GREY
                stack_path.append(nxt)
                iters.append((nxt, iter(edges.get(nxt, []))))
    return None


def reachable(edges: dict[str, list[str]], start: str) -> set[str]:
    seen, todo = {start}, [start]
    while todo:
        n = todo.pop()
        for t in edges.get(n, []):
            if t not in seen:
                seen.add(t)
                todo.append(t)
    return seen


def notes_on_disk(subj: Subject) -> list[str]:
    """Vault-relative paths of every .md file in the subject folder, ignoring dot-folders."""
    out = []
    for p in sorted(subj.dir.rglob("*.md")):
        rel_parts = p.relative_to(subj.dir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        out.append(p.relative_to(subj.vault).as_posix())
    return out


def notes_digest(subj: Subject) -> str:
    h = hashlib.sha256()
    for rel in notes_on_disk(subj):
        h.update(rel.encode("utf-8") + b"\0")
        h.update(hashlib.sha256((subj.vault / rel).read_bytes()).digest())
    return h.hexdigest()
