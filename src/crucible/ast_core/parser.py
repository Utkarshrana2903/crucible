from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tree_sitter import Language, Node, Parser, Query, QueryCursor, Tree
from tree_sitter_language_pack import get_language

EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
}


@dataclass(frozen=True, slots=True)
class ParsedFile:
    """Result of parsing a single source file with Tree-sitter."""

    path: Path
    language: str
    source_bytes: bytes
    tree: Tree

    @property
    def root_node(self) -> Node:
        return self.tree.root_node

    def node_text(self, node: Node) -> str:
        return self.source_bytes[node.start_byte : node.end_byte].decode(
            "utf-8", errors="replace"
        )

    def line_range(self, node: Node) -> tuple[int, int]:
        """Return 1-indexed (start_line, end_line) for SourceProvenance."""
        return node.start_point.row + 1, node.end_point.row + 1


class ASTParser:
    """Reusable Tree-sitter 0.27+ parser wrapper with language & parser caching."""

    def __init__(self) -> None:
        self._languages: dict[str, Language] = {}
        self._parsers: dict[str, Parser] = {}

    def detect_language(self, file_path: Path) -> str | None:
        return EXTENSION_TO_LANGUAGE.get(file_path.suffix.lower())

    def get_ts_language(self, language_name: str) -> Language:
        if language_name not in self._languages:
            self._languages[language_name] = get_language(language_name)  # type: ignore[arg-type]
        return self._languages[language_name]

    def get_ts_parser(self, language_name: str) -> Parser:
        if language_name not in self._parsers:
            lang = self.get_ts_language(language_name)
            self._parsers[language_name] = Parser(lang)
        return self._parsers[language_name]

    def parse_source(
        self,
        source: str | bytes,
        language_name: str,
        *,
        path: Path | None = None,
    ) -> ParsedFile:
        source_bytes = source.encode("utf-8") if isinstance(source, str) else source
        parser = self.get_ts_parser(language_name)
        tree = parser.parse(source_bytes)
        return ParsedFile(
            path=path or Path(f"<memory>.{language_name}"),
            language=language_name,
            source_bytes=source_bytes,
            tree=tree,
        )

    def parse_file(self, file_path: Path) -> ParsedFile | None:
        language = self.detect_language(file_path)
        if language is None or not file_path.is_file():
            return None
        source_bytes = file_path.read_bytes()
        return self.parse_source(source_bytes, language, path=file_path)

    def run_query(
        self,
        parsed: ParsedFile,
        scm_query: str,
    ) -> dict[str, list[Node]]:
        """Execute a Tree-sitter .scm query and return grouped captures."""
        lang = self.get_ts_language(parsed.language)
        query = Query(lang, scm_query)
        cursor = QueryCursor(query)
        raw_captures: dict[str, list[Node]] = cursor.captures(parsed.root_node)
        return raw_captures

    def query_matches(
        self,
        parsed: ParsedFile,
        scm_query: str,
    ) -> list[dict[str, list[Node]]]:
        """Execute a Tree-sitter .scm query and return per-match capture dicts."""
        lang = self.get_ts_language(parsed.language)
        query = Query(lang, scm_query)
        cursor = QueryCursor(query)
        matches: list[tuple[int, dict[str, Any]]] = cursor.matches(parsed.root_node)
        return [capture_map for _pattern_idx, capture_map in matches]