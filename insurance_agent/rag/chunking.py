"""Document loading (md/txt/pdf) and chunking with overlap. Each chunk keeps its document title,
because titles carry the coverage name that clause bodies often omit (an early retrieval bug showed this)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Document:
    doc_id: str
    title: str
    text: str
    source: str
    lang: str = "en"
    meta: dict = field(default_factory=dict)


@dataclass
class Chunk:
    chunk_id: str          # "<doc_id>#<n>" — this is the citation key
    doc_id: str
    title: str
    text: str
    source: str
    lang: str

    @property
    def embed_text(self) -> str:
        return f"{self.title}: {self.text}"


_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)           # classic front matter between dashed lines
_HEADER = re.compile(r"\A((?:(?:id|title|lang):[^\n]*\n)+)\s*\n")      # plain header lines, then a blank line


def _parse_front_matter(raw: str) -> tuple[dict, str]:
    """Metadata block at the top of a corpus file. Both layouts are accepted:
    plain `id:` / `title:` / `lang:` lines followed by a blank line (used by the shipped corpus), or the classic
    front matter between dashed lines."""
    m = _FRONT.match(raw) or _HEADER.match(raw)
    if not m:
        return {}, raw
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"')
    return meta, raw[m.end():]


def load_documents(corpus_dir: str | Path) -> list[Document]:
    docs: list[Document] = []
    for path in sorted(Path(corpus_dir).rglob("*")):
        if path.name.lower() == "readme.md" or not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix in {".md", ".txt"}:
            meta, body = _parse_front_matter(path.read_text(encoding="utf-8"))
            docs.append(Document(meta.get("id", path.stem), meta.get("title", path.stem), body.strip(),
                                 str(path.name), meta.get("lang", "en"), meta))
        elif suffix == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError as exc:
                raise RuntimeError("PDF ingestion needs `pip install pypdf`") from exc
            pages = [(p.extract_text() or "") for p in PdfReader(str(path)).pages]
            docs.append(Document(path.stem, path.stem.replace("_", " "), "\n\n".join(pages).strip(),
                                 path.name, "en", {"pages": len(pages)}))
    ids = [d.doc_id for d in docs]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate document ids in corpus: {sorted(dupes)}")
    return [d for d in docs if d.text]


def _windows(words: list[str], size: int, overlap: int) -> list[list[str]]:
    stride = size - overlap
    out, i = [], 0
    while True:
        out.append(words[i:i + size])
        if i + size >= len(words):
            return out
        i += stride


def chunk_document(doc: Document, chunk_words: int = 140, overlap_words: int = 25) -> list[Chunk]:
    if overlap_words >= chunk_words:
        raise ValueError("overlap must be smaller than chunk size")
    chunks: list[list[str]] = []
    cur: list[str] = []
    fresh = 0                                   # words added since the last flush (excludes carried overlap)
    for para in (p.strip() for p in re.split(r"\n\s*\n", doc.text) if p.strip()):
        words = para.split()
        if len(words) > chunk_words:            # oversized paragraph: flush, then window it
            if fresh:
                chunks.append(cur)
            chunks.extend(_windows(words, chunk_words, overlap_words))
            cur, fresh = [], 0
            continue
        if cur and len(cur) + len(words) > chunk_words and fresh:
            chunks.append(cur)
            cur, fresh = (cur[-overlap_words:] if overlap_words else []), 0
        cur = cur + words
        fresh += len(words)
    if fresh:
        chunks.append(cur)
    return [Chunk(f"{doc.doc_id}#{i}", doc.doc_id, doc.title, " ".join(t), doc.source, doc.lang)
            for i, t in enumerate(chunks)]
