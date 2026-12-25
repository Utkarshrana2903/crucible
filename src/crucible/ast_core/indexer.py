from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from tree_sitter import Node

from crucible.ast_core.parser import ASTParser, ParsedFile

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "node_modules",
        "dist",
        "build",
        ".next",
        ".crucible",
        "coverage",
    }
)

OPENAPI_CANDIDATE_NAMES: frozenset[str] = frozenset(
    {
        "openapi.json",
        "openapi.yaml",
        "openapi.yml",
        "swagger.json",
        "swagger.yaml",
        "swagger.yml",
    }
)

FRAMEWORK_HINTS: dict[str, tuple[str, ...]] = {
    "fastapi": ("from fastapi", "import fastapi", "FastAPI(", "APIRouter("),
    "flask": ("from flask", "import flask", "Flask(", "Blueprint("),
    "express": ("require('express')", 'require("express")', "from 'express'", 'from "express"'),
    "gin": ('"github.com/gin-gonic/gin"', "gin.Default()", "gin.New()"),
}


@dataclass(slots=True)
class SymbolRecord:
    name: str
    kind: str  # "function" | "class" | "struct"
    file_path: str
    line_start: int
    line_end: int


@dataclass(slots=True)
class RepoIndex:
    repo_root: Path
    source_files: list[Path] = field(default_factory=list)
    openapi_files: list[Path] = field(default_factory=list)
    detected_languages: list[str] = field(default_factory=list)
    detected_frameworks: list[str] = field(default_factory=list)
    symbols: list[SymbolRecord] = field(default_factory=list)


def _extract_top_level_symbols(parsed: ParsedFile, rel_path: str) -> list[SymbolRecord]:
    symbols: list[SymbolRecord] = []

    def _visit(node: Node) -> None:
        kind: str | None = None
        if node.type in {"function_definition", "function_declaration", "method_declaration"}:
            kind = "function"
        elif node.type in {"class_definition", "class_declaration", "interface_declaration"}:
            kind = "class"
        elif node.type == "type_spec":
            kind = "struct"

        if kind is not None:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                start_line, end_line = parsed.line_range(node)
                symbols.append(
                    SymbolRecord(
                        name=parsed.node_text(name_node),
                        kind=kind,
                        file_path=rel_path,
                        line_start=start_line,
                        line_end=end_line,
                    )
                )

        for child in node.children:
            if child.type in {
                "decorated_definition",
                "export_statement",
                "type_declaration",
                "function_definition",
                "function_declaration",
                "class_definition",
                "class_declaration",
                "interface_declaration",
                "type_spec",
            }:
                _visit(child)

    _visit(parsed.root_node)
    return symbols


def index_repository(repo_path: Path, parser: ASTParser | None = None) -> RepoIndex:
    """Walk a repository, detect stack/OpenAPI specs, and index top-level symbols."""
    root = repo_path.resolve()
    ast_parser = parser or ASTParser()
    languages: set[str] = set()
    frameworks: set[str] = set()
    result = RepoIndex(repo_root=root)

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        current_dir = Path(dirpath)

        for filename in sorted(filenames):
            full_path = current_dir / filename
            if filename.lower() in OPENAPI_CANDIDATE_NAMES:
                result.openapi_files.append(full_path)
                continue

            lang = ast_parser.detect_language(full_path)
            if lang is None:
                continue

            result.source_files.append(full_path)
            languages.add(lang)

            parsed = ast_parser.parse_file(full_path)
            if parsed is None:
                continue

            text_sample = parsed.source_bytes.decode("utf-8", errors="ignore")
            for fw_name, markers in FRAMEWORK_HINTS.items():
                if fw_name not in frameworks and any(m in text_sample for m in markers):
                    frameworks.add(fw_name)

            rel_path = full_path.relative_to(root).as_posix()
            result.symbols.extend(_extract_top_level_symbols(parsed, rel_path))

    result.detected_languages = sorted(languages)
    result.detected_frameworks = sorted(frameworks)
    return result