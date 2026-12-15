#!/usr/bin/env python3
"""
Content Indexing & Search Engine for SA Parliament Public Works Committee Archive.
- Reads public/data/catalog.json (or data/manifest.json) for document metadata.
- Incrementally downloads and extracts text from PDF, DOCX, and plain-text files
  using SHA-256 caching (data/content-cache.json) so unchanged files are skipped.
- Builds a compact inverted index at public/data/content-index.json.
- Supports sample testing (--limit, --doc-ids, --force) and CLI search (--query).
"""

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}

STOP_WORDS: Set[str] = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "has", "he", "in", "is", "it", "its", "of", "on", "or", "that",
    "the", "to", "was", "were", "will", "with", "this", "these", "those",
    "not", "but", "they", "their", "have", "had", "been", "which", "who",
}

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm"}


def tokenize(text: str) -> List[str]:
    """Normalize text into unique lowercase alphanumeric tokens (min length 2)."""
    words = re.findall(r"[a-z0-9]{2,}", text.lower())
    seen: Set[str] = set()
    tokens: List[str] = []
    for w in words:
        if w not in STOP_WORDS and w not in seen:
            seen.add(w)
            tokens.append(w)
    return tokens


def extract_text_from_file(filepath: str, extension: str) -> str:
    """Extract plain text from a downloaded document based on its extension."""
    ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"

    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise RuntimeError("pypdf is required for PDF extraction. Install with: pip install pypdf")
        reader = PdfReader(filepath)
        parts = []
        for page in reader.pages:
            page_text = page.extract_text()
            if page_text:
                parts.append(page_text)
        return "\n".join(parts)

    if ext == ".docx":
        try:
            import docx
        except ImportError:
            raise RuntimeError("python-docx is required for DOCX extraction. Install with: pip install python-docx")
        doc = docx.Document(filepath)
        return "\n".join(p.text for p in doc.paragraphs if p.text)

    if ext in TEXT_EXTENSIONS:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()

    return ""


def download_file(url: str, dest_path: str, timeout: int = 30) -> bool:
    """Download a file from URL to dest_path."""
    req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest_path, "wb") as out:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            out.write(chunk)
    return True


def load_json(path: str, default: Any) -> Any:
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))


def run_query(index_path: str, catalog_path: str, query: str) -> int:
    """Query the generated content-index.json from the CLI."""
    if not os.path.exists(index_path):
        print(f"Error: Index file not found at {index_path}", file=sys.stderr)
        return 1

    index_data = load_json(index_path, {})
    doc_ids: List[str] = index_data.get("doc_ids", [])
    terms: Dict[str, List[int]] = index_data.get("terms", {})

    query_tokens = tokenize(query)
    if not query_tokens:
        print("No valid search terms in query.")
        return 0

    matching_indices: Optional[Set[int]] = None
    for qt in query_tokens:
        term_matches: Set[int] = set()
        for term, indices in terms.items():
            if term.startswith(qt):
                term_matches.update(indices)
        if matching_indices is None:
            matching_indices = term_matches
        else:
            matching_indices &= term_matches

    matched_ids = [doc_ids[i] for i in sorted(matching_indices or set()) if i < len(doc_ids)]

    catalog = load_json(catalog_path, {})
    doc_map = {d.get("id"): d for d in catalog.get("documents", []) if d.get("id")}

    print(f"Query: {query!r} -> {len(matched_ids)} matching document(s)")
    for doc_id in matched_ids[:50]:
        doc = doc_map.get(doc_id, {})
        name = doc.get("name", "(unknown)")
        folder = doc.get("folder_path", "")
        print(f"  - [{doc_id}] {name} ({folder})")
    if len(matched_ids) > 50:
        print(f"  ... and {len(matched_ids) - 50} more.")
    return 0


def build_index(
    catalog_path: str,
    cache_path: str,
    output_path: str,
    limit: int = 0,
    doc_ids_filter: Optional[Set[str]] = None,
    force: bool = False,
) -> int:
    if not os.path.exists(catalog_path):
        print(f"Error: Catalog not found at {catalog_path}", file=sys.stderr)
        return 1

    catalog = load_json(catalog_path, {})
    documents: List[Dict[str, Any]] = catalog.get("documents", [])

    if doc_ids_filter:
        documents = [d for d in documents if d.get("id") in doc_ids_filter]

    print(f"Loaded {len(documents)} catalog entries (limit={limit}).")

    cache: Dict[str, List[str]] = load_json(cache_path, {})
    doc_ids: List[str] = []
    terms: Dict[str, List[int]] = {}

    processed = 0
    cache_hits = 0
    errors = 0
    skipped_ext = 0
    skipped_no_url = 0

    with tempfile.TemporaryDirectory() as tmpdir:
        for doc in documents:
            doc_id = doc.get("id")
            if not doc_id:
                continue

            ext = (doc.get("extension") or "").lower()
            if not ext.startswith(".") and ext:
                ext = f".{ext}"

            if ext not in {".pdf", ".docx"} and ext not in TEXT_EXTENSIONS:
                skipped_ext += 1
                continue

            sha = doc.get("sha256") or doc_id
            tokens: Optional[List[str]] = None if force else cache.get(sha)

            if tokens is not None:
                cache_hits += 1
            else:
                url = (
                    doc.get("release_url")
                    or doc.get("download_url")
                    or doc.get("direct_api_url")
                    or doc.get("url")
                )
                if not url:
                    skipped_no_url += 1
                    continue
                tmp_file = os.path.join(tmpdir, f"{doc_id}{ext}")
                try:
                    download_file(url, tmp_file)
                    text = extract_text_from_file(tmp_file, ext)
                    tokens = tokenize(text)
                    cache[sha] = tokens
                    processed += 1
                except Exception as exc:
                    errors += 1
                    print(f"Warning: Failed to index {doc_id} ({doc.get('name', '')}): {exc}", file=sys.stderr)
                    continue
                finally:
                    if os.path.exists(tmp_file):
                        os.remove(tmp_file)

            if tokens:
                idx = len(doc_ids)
                doc_ids.append(doc_id)
                for token in tokens:
                    terms.setdefault(token, []).append(idx)
                if limit > 0 and len(doc_ids) >= limit:
                    break

    save_json(cache_path, cache)
    save_json(
        output_path,
        {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "doc_count": len(doc_ids),
            "doc_ids": doc_ids,
            "terms": terms,
        },
    )

    print(
        f"Indexed {len(doc_ids)} documents ({len(terms)} unique terms). "
        f"Downloaded/parsed: {processed}, Cache hits: {cache_hits}, "
        f"Skipped (ext: {skipped_ext}, no_url: {skipped_no_url}), Errors: {errors}."
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and query the document content search index.")
    parser.add_argument("--catalog", default="public/data/catalog.json", help="Path to catalog.json")
    parser.add_argument("--cache", default="data/content-cache.json", help="Path to SHA-256 token cache")
    parser.add_argument("--output", default="public/data/content-index.json", help="Output inverted index path")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of documents to process (0 = unlimited)")
    parser.add_argument("--doc-ids", default="", help="Comma-separated list of specific document IDs to index")
    parser.add_argument("--force", action="store_true", help="Bypass cache and re-extract selected documents")
    parser.add_argument("--query", default="", help="Run a CLI search query against the built content index")
    args = parser.parse_args()

    if args.query:
        return run_query(args.output, args.catalog, args.query)

    doc_ids_filter = {x.strip() for x in args.doc_ids.split(",") if x.strip()} if args.doc_ids else None
    return build_index(
        catalog_path=args.catalog,
        cache_path=args.cache,
        output_path=args.output,
        limit=args.limit,
        doc_ids_filter=doc_ids_filter,
        force=args.force,
    )


if __name__ == "__main__":
    sys.exit(main())
