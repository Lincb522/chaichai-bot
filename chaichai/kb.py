"""本地结构化知识库：Markdown 分块 + CJK Bigram/Unigram + 英文词元 SQLite FTS5 混合检索。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import threading

from .storage import Storage

_ASCII_WORD_RE = re.compile(r"[a-z0-9][a-z0-9._+-]{0,31}", re.I)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_STOP_WORDS = {
    "的", "了", "吗", "呢", "啊", "吧", "呀", "嘛", "是", "在", "我", "你", "他", "她", "它",
    "们", "这", "那", "有", "和", "就", "都", "也", "很", "还", "不", "个", "一", "下", "上",
    "请问", "一下", "怎么", "如何", "什么", "为什么", "可以", "能不能", "有没有", "是否", "这个", "那个",
    "the", "is", "are", "a", "an", "to", "of", "in", "for", "and", "or", "how", "what", "why",
}


def tokenize_for_fts(text: str) -> str:
    """将中英文混合文本切分为适配 SQLite FTS5 的词元串（英文词 + 中文 2-gram + 关键 1-gram）。"""
    src = str(text or "").lower()
    tokens: list[str] = []
    for m in _ASCII_WORD_RE.finditer(src):
        w = m.group(0).strip("._+-")
        if len(w) >= 2 or w in {"p", "0", "1", "2", "3", "4", "5", "6"}:
            if w not in _STOP_WORDS:
                tokens.append(w)
    for m in _CJK_RUN_RE.finditer(src):
        run = m.group(0)
        n = len(run)
        if n == 1:
            if run not in _STOP_WORDS:
                tokens.append(run)
            continue
        for i in range(n - 1):
            bg = run[i : i + 2]
            if bg not in _STOP_WORDS:
                tokens.append(bg)
        for ch in run:
            if ch not in _STOP_WORDS:
                tokens.append(ch)
    return " ".join(tokens)


def extract_query_terms(query: str) -> list[str]:
    """抽取查询词元（优先保留英文词和中文 2-gram，避免单字噪声过多）。"""
    src = str(query or "").lower()
    terms: list[str] = []
    for m in _ASCII_WORD_RE.finditer(src):
        w = m.group(0).strip("._+-")
        if len(w) >= 2 and w not in _STOP_WORDS:
            terms.append(w)
    for m in _CJK_RUN_RE.finditer(src):
        run = m.group(0)
        if len(run) == 1:
            if run not in _STOP_WORDS:
                terms.append(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                if bg not in _STOP_WORDS:
                    terms.append(bg)
    # Deduplicate preserving order, cap at 18 terms
    return list(dict.fromkeys(terms))[:18]


@dataclass(frozen=True)
class KnowledgeChunk:
    chunk_id: str
    app: str              # general | custom
    source: str           # filename or faq#<id>
    doc_title: str
    section: str
    tags: str
    content: str
    score: float = 0.0


def parse_markdown_chunks(path: Path) -> list[KnowledgeChunk]:
    """按 ## / ### 标题切分 Markdown 知识文档，保留文档元数据与标题层级。"""
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    lines = text.split("\n")
    doc_title = path.stem
    app = "general"
    tags = ""
    body_start = 0

    for idx, raw in enumerate(lines[:15]):
        s = raw.strip()
        if s.startswith("# ") and doc_title == path.stem:
            doc_title = s[2:].strip()
            body_start = max(body_start, idx + 1)
        elif s.lower().startswith("app:"):
            app = s.split(":", 1)[1].strip().lower() or "general"
            body_start = max(body_start, idx + 1)
        elif s.lower().startswith("tags:"):
            tags = s.split(":", 1)[1].strip()
            body_start = max(body_start, idx + 1)
        elif s.startswith("## "):
            body_start = idx
            break

    chunks: list[KnowledgeChunk] = []
    h2 = ""
    h3 = ""
    buf: list[str] = []

    def flush() -> None:
        content = "\n".join(buf).strip()
        if not content:
            return
        sec = " / ".join(x for x in (h2, h3) if x) or doc_title
        cid = f"{path.name}#{len(chunks) + 1}"
        chunks.append(
            KnowledgeChunk(
                chunk_id=cid,
                app=app,
                source=path.name,
                doc_title=doc_title,
                section=sec,
                tags=tags,
                content=content,
            )
        )

    for raw in lines[body_start:]:
        s = raw.strip()
        if s.startswith("## "):
            flush()
            buf = []
            h2 = s[3:].strip()
            h3 = ""
        elif s.startswith("### "):
            flush()
            buf = []
            h3 = s[4:].strip()
        else:
            buf.append(raw)
    flush()
    return chunks


class KnowledgeBase:
    """内置 Markdown + 动态 FAQ 混合检索引擎（内存 FTS5 + 自动回退纯 Python BM25 风格打分）。"""

    def __init__(self, knowledge_dir: Path, storage: Storage):
        self.knowledge_dir = knowledge_dir
        self.storage = storage
        self._lock = threading.RLock()
        self._chunks: list[KnowledgeChunk] = []
        self._fts_conn: sqlite3.Connection | None = None
        self._has_fts5 = False
        self._dir_sig: tuple[tuple[str, int, int], ...] = ()
        self.rebuild()

    def _compute_dir_signature(self) -> tuple[tuple[str, int, int], ...]:
        if not self.knowledge_dir.is_dir():
            return ()
        sig: list[tuple[str, int, int]] = []
        for md in sorted(self.knowledge_dir.glob("*.md")):
            try:
                st = md.stat()
                sig.append((md.name, int(st.st_mtime_ns), int(st.st_size)))
            except OSError:
                continue
        return tuple(sig)

    def reload_if_changed(self) -> int | None:
        """若知识库目录中的 Markdown 文档有新增、删除或修改，自动重建 FTS5 索引并返回新块数。"""
        sig = self._compute_dir_signature()
        with self._lock:
            if sig == self._dir_sig:
                return None
        return self.rebuild()

    @property
    def chunk_count(self) -> int:
        with self._lock:
            return len(self._chunks)

    def rebuild(self) -> int:
        dir_sig = self._compute_dir_signature()
        chunks: list[KnowledgeChunk] = []
        if self.knowledge_dir.is_dir():
            for md in sorted(self.knowledge_dir.glob("*.md")):
                chunks.extend(parse_markdown_chunks(md))
        for faq in self.storage.list_faqs():
            chunks.append(
                KnowledgeChunk(
                    chunk_id=f"faq#{faq['id']}",
                    app=(faq.get("app") or "general").lower(),
                    source=f"动态FAQ #{faq['id']}",
                    doc_title="群主补充 FAQ",
                    section=faq["title"],
                    tags=faq.get("tags") or "",
                    content=faq["content"],
                )
            )
        with self._lock:
            self._dir_sig = dir_sig
            self._chunks = chunks
            if self._fts_conn is not None:
                try:
                    self._fts_conn.close()
                except Exception:
                    pass
                self._fts_conn = None
            try:
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                conn.execute(
                    """CREATE VIRTUAL TABLE kb_fts USING fts5(
                        idx UNINDEXED,
                        app UNINDEXED,
                        title_tok,
                        tags_tok,
                        body_tok,
                        tokenize='unicode61'
                    )"""
                )
                rows = [
                    (
                        i,
                        ch.app,
                        tokenize_for_fts(f"{ch.doc_title} {ch.section}"),
                        tokenize_for_fts(ch.tags),
                        tokenize_for_fts(ch.content),
                    )
                    for i, ch in enumerate(chunks)
                ]
                conn.executemany(
                    "INSERT INTO kb_fts(idx, app, title_tok, tags_tok, body_tok) VALUES(?,?,?,?,?)",
                    rows,
                )
                old_conn = self._fts_conn
                self._fts_conn = conn
                self._has_fts5 = True
                if old_conn is not None:
                    try:
                        old_conn.close()
                    except Exception:
                        pass
            except sqlite3.OperationalError:
                self._has_fts5 = False
                self._fts_conn = None
        return len(chunks)

    def close(self) -> None:
        with self._lock:
            if self._fts_conn is not None:
                try:
                    self._fts_conn.close()
                except Exception:
                    pass
                self._fts_conn = None

    def infer_app_hint(self, query: str) -> str | None:
        return None

    def search(
        self,
        query: str,
        top_k: int = 4,
        app_hint: str | None = None,
        *,
        allowed_apps: set[str] | tuple[str, ...] | None = None,
    ) -> list[KnowledgeChunk]:
        allowed_set = {a.strip().lower() for a in allowed_apps if a and a.strip()} if allowed_apps is not None else None
        if allowed_set is not None and not allowed_set:
            return []
        terms = extract_query_terms(query)
        if not terms:
            return []
        hint = app_hint or self.infer_app_hint(query)
        if allowed_set is not None and hint not in allowed_set:
            hint = None
        q_low = query.lower().strip()

        with self._lock:
            scored: dict[int, float] = {}
            if self._has_fts5 and self._fts_conn is not None:
                fts_query = " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)
                try:
                    rows = self._fts_conn.execute(
                        "SELECT idx, bm25(kb_fts, 0.0, 0.0, 4.0, 3.0, 1.0) AS rank FROM kb_fts WHERE kb_fts MATCH ? ORDER BY rank LIMIT ?",
                        (fts_query, max(top_k * 8, 24)),
                    ).fetchall()
                    for idx_val, rank in rows:
                        iv = int(idx_val)
                        if allowed_set is not None and self._chunks[iv].app not in allowed_set:
                            continue
                        # bm25 in sqlite FTS5 is negative (more negative = better match)
                        scored[iv] = max(0.05, -float(rank))
                except sqlite3.OperationalError:
                    scored = {}

            # Supplemental lexical boost (also acts as full fallback if FTS5 unavailable)
            for idx_val, ch in enumerate(self._chunks):
                if allowed_set is not None and ch.app not in allowed_set:
                    continue
                if self._has_fts5 and scored and idx_val not in scored:
                    continue
                sec_low = f"{ch.doc_title} {ch.section}".lower()
                tag_low = ch.tags.lower()
                body_low = ch.content.lower()
                hit_terms = 0
                bonus = 0.0
                for t in terms:
                    in_sec = t in sec_low
                    in_tag = t in tag_low
                    in_body = t in body_low
                    if in_sec or in_tag or in_body:
                        hit_terms += 1
                        weight = 2.2 if t.isascii() and len(t) >= 3 else 1.4 if len(t) >= 2 else 0.5
                        if in_sec:
                            bonus += weight * 2.2
                        if in_tag:
                            bonus += weight * 1.6
                        if in_body:
                            bonus += weight * 1.0
                if hit_terms == 0:
                    continue
                coverage = hit_terms / max(1, len(terms))
                if len(q_low) >= 3 and q_low in body_low:
                    bonus += 4.0
                base = scored.get(idx_val, 0.0)
                total = base * 0.45 + bonus * (0.6 + coverage)
                if hint and ch.app == hint:
                    total *= 1.25
                elif hint and ch.app not in {hint, "general"}:
                    total *= 0.78
                if ch.chunk_id.startswith("faq#"):
                    total *= 1.2  # 群主手动教的 FAQ 略微优先
                scored[idx_val] = total

            ordered = sorted(scored.items(), key=lambda kv: kv[1], reverse=True)[:top_k]
            return [
                KnowledgeChunk(
                    chunk_id=self._chunks[i].chunk_id,
                    app=self._chunks[i].app,
                    source=self._chunks[i].source,
                    doc_title=self._chunks[i].doc_title,
                    section=self._chunks[i].section,
                    tags=self._chunks[i].tags,
                    content=self._chunks[i].content,
                    score=round(sc, 3),
                )
                for i, sc in ordered
                if sc >= 1.2
            ]

    def format_context(self, chunks: list[KnowledgeChunk], max_chars: int = 3600) -> str:
        parts: list[str] = []
        used = 0
        for i, ch in enumerate(chunks, 1):
            block = f"[本地知识 {i} · {ch.app.upper()} · {ch.doc_title} / {ch.section}]\n{ch.content}\n"
            if used + len(block) > max_chars and parts:
                break
            parts.append(block)
            used += len(block)
        return "\n".join(parts).strip()
