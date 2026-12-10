"""LangChain-powered multi-format RAG knowledge base and local LLM reply generator."""

from html.parser import HTMLParser
import io
import json
import logging
import math
from pathlib import Path
import re
from typing import Any, Optional
import xml.etree.ElementTree as ET
import zipfile

import httpx
from langchain_core.documents import Document
from langchain_core.prompts import ChatPromptTemplate
from langchain_text_splitters import RecursiveCharacterTextSplitter
import numpy as np
from pypdf import PdfReader
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import KBDocument

logger = logging.getLogger(__name__)


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip = False
        elif tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "br", "tr"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self._parts.append(data.strip())

    def get_text(self) -> str:
        return re.sub(r"\n{3,}", "\n\n", " ".join(self._parts)).strip()


def extract_text_from_bytes(filename: str, raw_bytes: bytes) -> tuple[str, str]:
    """Extract plain text and detected source_type from PDF, DOCX, HTML, or TXT/MD bytes."""
    lower = filename.lower()
    if lower.endswith(".pdf"):
        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [p.extract_text() or "" for p in reader.pages]
        return "\n\n".join(pages).strip(), "pdf"

    if lower.endswith(".docx"):
        try:
            import docx  # type: ignore
            document = docx.Document(io.BytesIO(raw_bytes))
            return "\n".join(p.text for p in document.paragraphs if p.text.strip()), "docx"
        except ImportError:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                xml_data = zf.read("word/document.xml")
            root = ET.fromstring(xml_data)
            texts = [el.text for el in root.iter() if el.tag.endswith("}t") and el.text]
            return " ".join(texts).strip(), "docx"

    if lower.endswith((".html", ".htm")):
        html_str = raw_bytes.decode("utf-8", errors="ignore")
        return extract_text_from_html(html_str), "html"

    return raw_bytes.decode("utf-8", errors="ignore").strip(), "markdown" if lower.endswith(".md") else "text"


def extract_text_from_html(html_str: str) -> str:
    try:
        from bs4 import BeautifulSoup  # type: ignore
        soup = BeautifulSoup(html_str, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        return re.sub(r"\s+", " ", soup.get_text(" ")).strip()
    except ImportError:
        parser = _HTMLTextExtractor()
        parser.feed(html_str)
        return parser.get_text()


class LocalHybridVectorIndex:
    """Persistent hybrid vector + lexical index using hashed dense embeddings (zero external runtime deps)."""

    def __init__(self, index_path: Path, dim: int = 384) -> None:
        self.index_path = index_path
        self.dim = dim
        self.chunks: list[dict[str, Any]] = []
        self._vectors: Optional[np.ndarray] = None
        self._load()

    def _embed(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        tokens = re.findall(r"[a-z0-9\u4e00-\u9fff]+", text.lower())
        if not tokens:
            return vec
        # Unigrams + character 3-grams hashed into dense vector
        for tok in tokens:
            idx = hash(tok) % self.dim
            vec[idx] += 1.0
            if len(tok) >= 3:
                for i in range(len(tok) - 2):
                    g_idx = hash(tok[i : i + 3]) % self.dim
                    vec[g_idx] += 0.35
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec /= norm
        return vec

    def _rebuild_matrix(self) -> None:
        if not self.chunks:
            self._vectors = None
            return
        self._vectors = np.vstack([self._embed(c.get("searchable", c["content"])) for c in self.chunks])

    def _load(self) -> None:
        if self.index_path.exists():
            try:
                self.chunks = json.loads(self.index_path.read_text(encoding="utf-8"))
                self._rebuild_matrix()
            except Exception as exc:
                logger.warning("Failed to load vector index: %s", exc)
                self.chunks = []

    def _save(self) -> None:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        self.index_path.write_text(json.dumps(self.chunks, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_documents(self, docs: list[Document]) -> int:
        for d in docs:
            title = d.metadata.get("title", "")
            searchable = f"{title}\n{d.page_content}" if title else d.page_content
            self.chunks.append({"content": d.page_content, "searchable": searchable, "metadata": d.metadata})
        self._rebuild_matrix()
        self._save()
        return len(docs)

    def delete_by_doc_id(self, doc_id: int) -> None:
        self.chunks = [c for c in self.chunks if c.get("metadata", {}).get("doc_id") != doc_id]
        self._rebuild_matrix()
        self._save()

    def search(self, query: str, top_k: int = 4, language: Optional[str] = None) -> list[dict[str, Any]]:
        if not self.chunks or self._vectors is None:
            return []
        q_vec = self._embed(query)
        cos_scores = self._vectors @ q_vec
        q_tokens = set(re.findall(r"[a-z0-9\u4e00-\u9fff]+", query.lower()))

        scored: list[tuple[float, dict[str, Any]]] = []
        for idx, chunk in enumerate(self.chunks):
            meta = chunk.get("metadata", {})
            if language and meta.get("language") and meta.get("language") != language:
                lang_penalty = 0.05
            else:
                lang_penalty = 0.0

            searchable = chunk.get("searchable", chunk["content"])
            c_tokens = set(re.findall(r"[a-z0-9\u4e00-\u9fff]+", searchable.lower()))
            overlap = len(q_tokens & c_tokens) / max(1, math.sqrt(len(q_tokens) * max(1, len(c_tokens))))
            score = float(0.65 * cos_scores[idx] + 0.35 * overlap - lang_penalty)
            scored.append((score, chunk))

        scored.sort(key=lambda item: item[0], reverse=True)
        results = []
        for score, chunk in scored[:top_k]:
            if score <= 0.01:
                continue
            results.append({
                "content": chunk["content"],
                "score": round(score, 4),
                "metadata": chunk.get("metadata", {}),
            })
        return results


RAG_PROMPT = ChatPromptTemplate.from_messages([
    (
        "system",
        "You are an intelligent, polite customer service AI assistant. "
        "Answer the customer's question accurately using ONLY the provided company knowledge context. "
        "If the context does not contain the answer, state clearly what you found and offer to connect them with a specialist. "
        "Keep replies concise (under 140 words).\n\n"
        "Knowledge Context:\n{context}\n\nRecent Conversation:\n{history}",
    ),
    ("human", "{question}"),
])


class RAGService:
    """Manages multi-format document ingestion, vector indexing, retrieval, and local LLM generation."""

    def __init__(self) -> None:
        settings = get_settings()
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=600,
            chunk_overlap=100,
            separators=["\n\n", "\n", ". ", " ", ""],
        )
        self.index = LocalHybridVectorIndex(Path(settings.kb_data_dir) / "vector_index.json")

    def ingest_text(
        self,
        db: Session,
        title: str,
        content: str,
        source_type: str = "text",
        source_ref: Optional[str] = None,
        language: str = "en",
        metadata: Optional[dict[str, Any]] = None,
    ) -> KBDocument:
        kb_doc = KBDocument(
            title=title,
            source_type=source_type,
            source_ref=source_ref,
            language=language,
            char_count=len(content),
            status="indexing",
            extra_data=metadata or {},
        )
        db.add(kb_doc)
        db.flush()

        raw_doc = Document(
            page_content=content,
            metadata={
                "doc_id": kb_doc.id,
                "title": title,
                "source_type": source_type,
                "language": language,
                **(metadata or {}),
            },
        )
        chunks = self.splitter.split_documents([raw_doc])
        for idx, ch in enumerate(chunks):
            ch.metadata["chunk_index"] = idx

        count = self.index.add_documents(chunks)
        kb_doc.chunk_count = count
        kb_doc.status = "indexed"
        db.flush()
        return kb_doc

    async def ingest_url(self, db: Session, url: str, title: Optional[str] = None, language: str = "en") -> KBDocument:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            text = extract_text_from_html(resp.text)
        return self.ingest_text(
            db=db,
            title=title or url,
            content=text,
            source_type="url",
            source_ref=url,
            language=language,
        )

    def delete_document(self, db: Session, doc_id: int) -> bool:
        doc = db.get(KBDocument, doc_id)
        if not doc:
            return False
        self.index.delete_by_doc_id(doc_id)
        db.delete(doc)
        db.flush()
        return True

    def retrieve(self, query: str, top_k: int = 4, language: Optional[str] = None) -> list[dict[str, Any]]:
        return self.index.search(query=query, top_k=top_k, language=language)

    async def generate_reply(
        self,
        question: str,
        history_lines: list[str],
        top_k: int = 3,
    ) -> tuple[str, list[dict[str, Any]]]:
        sources = self.retrieve(question, top_k=top_k)
        context_block = "\n\n".join(
            f"[{i+1}] ({s['metadata'].get('title', 'KB')}): {s['content']}"
            for i, s in enumerate(sources)
        ) or "No matching knowledge base entry found."
        history_block = "\n".join(history_lines[-6:]) or "No prior messages."

        settings = get_settings()
        rendered_messages = RAG_PROMPT.format_messages(
            context=context_block,
            history=history_block,
            question=question,
        )

        if settings.llm_backend in {"ollama", "vllm"}:
            llm_answer = await self._call_local_llm(rendered_messages)
            if llm_answer:
                return llm_answer, sources

        # Grounded local extractive fallback when running in mock mode or if local LLM server is offline
        if sources:
            top = sources[0]
            title = top["metadata"].get("title", "Knowledge Base")
            snippet = top["content"].strip()
            if len(snippet) > 360:
                snippet = snippet[:357].rsplit(" ", 1)[0] + "..."
            reply = f"Based on our {title}: {snippet}"
            if len(sources) > 1:
                second_title = sources[1]["metadata"].get("title", "KB")
                if second_title != title:
                    reply += f" (Related reference: {second_title}.)"
            return reply, sources

        return (
            "Thank you for reaching out! I could not find an exact match in our knowledge base yet. "
            "Could you share a bit more detail, or let me know if you'd like me to connect you with a human specialist?",
            [],
        )

    async def _call_local_llm(self, messages: list[Any]) -> Optional[str]:
        settings = get_settings()
        formatted = [
            {"role": "system" if m.type == "system" else "user", "content": m.content}
            for m in messages
        ]
        try:
            async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
                if settings.llm_backend == "ollama":
                    resp = await client.post(
                        f"{settings.llm_base_url.rstrip('/')}/api/chat",
                        json={"model": settings.llm_model, "messages": formatted, "stream": False},
                    )
                    resp.raise_for_status()
                    return resp.json().get("message", {}).get("content", "").strip() or None

                resp = await client.post(
                    f"{settings.llm_base_url.rstrip('/')}/v1/chat/completions",
                    json={"model": settings.llm_model, "messages": formatted, "temperature": 0.2},
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"].strip() or None
        except Exception as exc:
            logger.warning("Local LLM backend (%s) unavailable, using grounded fallback: %s", settings.llm_backend, exc)
            return None


rag_service = RAGService()
