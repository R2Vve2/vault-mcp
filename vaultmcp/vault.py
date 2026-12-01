"""A markdown vault (Obsidian-compatible) with a from-scratch BM25 search index.

Understands: YAML-style front matter (title, tags), inline #tags, [[wikilinks]] and
[[link|alias]], headings. Notes are split into sections by heading so search results
point to the relevant part of a long note, not just the file.

The index refreshes itself cheaply: every call compares file modification times and
re-parses only notes that changed, so edits made in Obsidian show up immediately.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

NOTE_EXT = {".md", ".markdown", ".txt"}
SKIP_DIRS = {".obsidian", ".git", ".trash", "node_modules", ".venv"}
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
TAG = re.compile(r"(?<![\w/#])#([A-Za-z؀-ۿ][\w؀-ۿ/-]*)")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$", re.MULTILINE)
TOKEN = re.compile(r"[\w؀-ۿ]+", re.UNICODE)
STOP = set("a an and are as at be by for from has have in is it its of on or that the this to was were "
           "will with you your i we they he she not but if then so do does did".split())


def tokenize(text: str) -> list[str]:
    return [t for t in (m.lower() for m in TOKEN.findall(text)) if t not in STOP and len(t) > 1]


class VaultError(ValueError):
    pass


@dataclass
class Section:
    note: str
    heading: str
    text: str
    tokens: list[str] = field(default_factory=list)


@dataclass
class Note:
    path: str  # relative POSIX path, e.g. "projects/minivec.md"
    title: str
    text: str
    body: str
    tags: set[str]
    links: set[str]  # normalised link targets (lower-case stem)
    mtime: float
    sections: list[Section]


def parse_front_matter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    meta: dict = {}
    key = None
    for line in text[3:end].strip().splitlines():
        if re.match(r"^\s*-\s+", line) and key:  # YAML list item
            meta.setdefault(key, [])
            if isinstance(meta[key], list):
                meta[key].append(line.split("-", 1)[1].strip().strip("'\""))
            continue
        if ":" in line:
            key, _, val = line.partition(":")
            key, val = key.strip(), val.strip()
            if val.startswith("[") and val.endswith("]"):
                meta[key] = [v.strip().strip("'\"") for v in val[1:-1].split(",") if v.strip()]
            elif val:
                meta[key] = val.strip("'\"")
            else:
                meta[key] = []
    return meta, text[end + 4:].lstrip("\n")


def split_sections(note_path: str, title: str, body: str) -> list[Section]:
    sections, last, heading = [], 0, title
    for m in HEADING.finditer(body):
        chunk = body[last:m.start()].strip()
        if chunk:
            sections.append(Section(note_path, heading, chunk))
        heading, last = m.group(2).strip(), m.end()
    tail = body[last:].strip()
    if tail or not sections:
        sections.append(Section(note_path, heading, tail))
    for s in sections:
        s.tokens = tokenize(f"{title} {s.heading} {s.text}")
    return sections


def link_key(name: str) -> str:
    return Path(name.strip()).stem.lower()


class BM25:
    """Okapi BM25: score(q, d) = sum_t idf(t) * tf*(k1+1) / (tf + k1*(1 - b + b*|d|/avgdl))."""

    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tfs = [Counter(d) for d in docs]
        self.lens = [len(d) for d in docs]
        self.avgdl = sum(self.lens) / max(1, len(docs))
        df = Counter(t for d in docs for t in set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: list[str]) -> list[float]:
        out = []
        for tf, dl in zip(self.tfs, self.lens, strict=True):
            s = 0.0
            for t in query:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            out.append(s)
        return out


class Vault:
    def __init__(self, root: str | Path, read_only: bool = False):
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir():
            raise VaultError(f"vault folder not found: {self.root}")
        self.read_only = read_only
        self.notes: dict[str, Note] = {}
        self._bm25: BM25 | None = None
        self._sections: list[Section] = []
        self.refresh()

    # ------------------------------------------------------------------ indexing
    def _files(self):
        for p in self.root.rglob("*"):
            if p.suffix.lower() in NOTE_EXT and p.is_file() and not (set(p.relative_to(self.root).parts) & SKIP_DIRS):
                yield p

    def _parse(self, p: Path) -> Note:
        text = p.read_text(encoding="utf-8", errors="replace")
        meta, body = parse_front_matter(text)
        rel = p.relative_to(self.root).as_posix()
        title = str(meta.get("title") or p.stem)
        fm_tags = meta.get("tags", [])
        fm_tags = [fm_tags] if isinstance(fm_tags, str) else fm_tags
        tags = {t.lstrip("#").lower() for t in fm_tags} | {t.lower() for t in TAG.findall(body)}
        links = {link_key(m) for m in WIKILINK.findall(body)}
        return Note(rel, title, text, body, tags, links, p.stat().st_mtime, split_sections(rel, title, body))

    def refresh(self) -> bool:
        """Re-parse new/changed notes and drop deleted ones. Returns True if anything changed."""
        seen, changed = set(), False
        for p in self._files():
            rel = p.relative_to(self.root).as_posix()
            seen.add(rel)
            old = self.notes.get(rel)
            if old is None or old.mtime != p.stat().st_mtime:
                self.notes[rel] = self._parse(p)
                changed = True
        for rel in set(self.notes) - seen:
            del self.notes[rel]
            changed = True
        if changed or self._bm25 is None:
            self._sections = [s for n in self.notes.values() for s in n.sections]
            self._bm25 = BM25([s.tokens for s in self._sections])
        return changed

    # ------------------------------------------------------------------ paths & safety
    def resolve(self, rel: str, must_exist: bool = True) -> Path:
        """Map a user/LLM supplied path into the vault, refusing anything that escapes it."""
        rel = rel.strip().replace("\\", "/")
        if not rel:
            raise VaultError("empty path")
        if Path(rel).suffix.lower() not in NOTE_EXT:
            rel += ".md"
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise VaultError("path escapes the vault")
        if set(p.relative_to(self.root).parts) & SKIP_DIRS:
            raise VaultError("path is inside a hidden/system folder")
        if must_exist and not p.is_file():
            match = self.find_by_name(rel)
            if match is None:
                raise VaultError(f"note not found: {rel}")
            return self.root / match
        return p

    def find_by_name(self, name: str) -> str | None:
        key = link_key(name)
        for rel, note in self.notes.items():
            if link_key(rel) == key or note.title.lower() == name.lower():
                return rel
        return None

    def _check_writable(self):
        if self.read_only:
            raise VaultError("vault is opened read-only")

    # ------------------------------------------------------------------ queries
    def search(self, query: str, limit: int = 8, tag: str | None = None, folder: str | None = None) -> list[dict]:
        self.refresh()
        q = tokenize(query)
        if not q:
            return []
        scores = self._bm25.scores(q)
        best: dict[str, tuple[float, Section]] = {}
        for s, sec in zip(scores, self._sections, strict=True):
            if s <= 0:
                continue
            note = self.notes[sec.note]
            if tag and tag.lstrip("#").lower() not in note.tags:
                continue
            if folder and not sec.note.startswith(folder.strip("/") + "/"):
                continue
            if sec.note not in best or s > best[sec.note][0]:  # best section per note
                best[sec.note] = (s, sec)
        ranked = sorted(best.values(), key=lambda x: -x[0])[:limit]
        return [{"path": sec.note, "title": self.notes[sec.note].title, "section": sec.heading,
                 "score": round(score, 3), "snippet": snippet(sec.text, q)} for score, sec in ranked]

    def read(self, rel: str) -> dict:
        self.refresh()
        p = self.resolve(rel)
        note = self.notes[p.relative_to(self.root).as_posix()]
        return {"path": note.path, "title": note.title, "tags": sorted(note.tags),
                "links": sorted(note.links), "backlinks": self.backlinks(note.path), "content": note.text}

    def list_notes(self, folder: str | None = None, tag: str | None = None) -> list[dict]:
        self.refresh()
        out = []
        for n in sorted(self.notes.values(), key=lambda n: n.path):
            if folder and not n.path.startswith(folder.strip("/") + "/"):
                continue
            if tag and tag.lstrip("#").lower() not in n.tags:
                continue
            out.append({"path": n.path, "title": n.title, "tags": sorted(n.tags)})
        return out

    def recent(self, limit: int = 10) -> list[dict]:
        self.refresh()
        notes = sorted(self.notes.values(), key=lambda n: -n.mtime)[:limit]
        return [{"path": n.path, "title": n.title,
                 "modified": datetime.fromtimestamp(n.mtime).isoformat(timespec="minutes")} for n in notes]

    def backlinks(self, rel: str) -> list[str]:
        key = link_key(rel)
        title = self.notes.get(rel).title.lower() if rel in self.notes else key
        return sorted(n.path for n in self.notes.values() if key in n.links or title in n.links)

    def tags(self) -> dict[str, int]:
        self.refresh()
        counts = Counter(t for n in self.notes.values() for t in n.tags)
        return dict(counts.most_common())

    def related(self, rel: str, limit: int = 5) -> list[dict]:
        """Blend of graph signals (direct links, backlinks, shared tags) and text similarity."""
        self.refresh()
        src = self.notes[self.resolve(rel).relative_to(self.root).as_posix()]
        scores: dict[str, float] = defaultdict(float)
        for n in self.notes.values():
            if n.path == src.path:
                continue
            if link_key(n.path) in src.links:
                scores[n.path] += 3
            if link_key(src.path) in n.links:
                scores[n.path] += 3
            scores[n.path] += 1.5 * len(src.tags & n.tags)
        top_terms = [t for t, _ in Counter(tokenize(src.body)).most_common(12)]
        text_hits = self.search(" ".join(top_terms), limit=20) if top_terms else []
        top = max((h["score"] for h in text_hits), default=1) or 1
        for h in text_hits:
            if h["path"] != src.path:
                scores[h["path"]] += 2 * h["score"] / top
        ranked = sorted(((s, p) for p, s in scores.items() if s > 0), reverse=True)[:limit]
        return [{"path": p, "title": self.notes[p].title, "score": round(s, 2)} for s, p in ranked]

    # ------------------------------------------------------------------ writes
    def create(self, rel: str, content: str, tags: list[str] | None = None, overwrite: bool = False) -> str:
        self._check_writable()
        p = self.resolve(rel, must_exist=False)
        if p.exists() and not overwrite:
            raise VaultError(f"note already exists: {p.relative_to(self.root).as_posix()}")
        p.parent.mkdir(parents=True, exist_ok=True)
        if tags:
            content = "---\ntags: [" + ", ".join(t.lstrip("#") for t in tags) + "]\n---\n\n" + content
        p.write_text(content, encoding="utf-8")
        self.refresh()
        return p.relative_to(self.root).as_posix()

    def append(self, rel: str, text: str, heading: str | None = None) -> str:
        self._check_writable()
        p = self.resolve(rel)
        current = p.read_text(encoding="utf-8")
        block = (f"\n\n## {heading}\n" if heading else "\n\n") + text.strip() + "\n"
        p.write_text(current.rstrip("\n") + block, encoding="utf-8")
        self.refresh()
        return p.relative_to(self.root).as_posix()

    def daily(self, text: str, day: date | None = None, folder: str = "Daily") -> str:
        self._check_writable()
        day = day or date.today()
        rel = f"{folder}/{day.isoformat()}.md"
        stamp = datetime.now().strftime("%H:%M")
        p = self.resolve(rel, must_exist=False)
        if not p.exists():
            return self.create(rel, f"# {day.isoformat()}\n\n- {stamp} {text.strip()}\n")
        p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + f"\n- {stamp} {text.strip()}\n", encoding="utf-8")
        self.refresh()
        return rel


def snippet(text: str, terms: list[str], width: int = 220) -> str:
    low = text.lower()
    pos = min((low.find(t) for t in terms if low.find(t) >= 0), default=0)
    start = max(0, pos - width // 3)
    out = text[start:start + width].replace("\n", " ").strip()
    return ("..." if start > 0 else "") + out + ("..." if start + width < len(text) else "")
