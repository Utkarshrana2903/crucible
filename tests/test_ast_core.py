from pathlib import Path

from crucible.ast_core.indexer import index_repository
from crucible.ast_core.parser import ASTParser


def test_parser_python_and_query_captures() -> None:
    parser = ASTParser()
    source = """
from fastapi import FastAPI
app = FastAPI()

@app.get("/health")
def health():
    return {"ok": True}
"""
    parsed = parser.parse_source(source, "python")
    assert parsed.language == "python"

    captures = parser.run_query(
        parsed,
        """
        (function_definition name: (identifier) @fn.name)
        """,
    )
    names = [parsed.node_text(n) for n in captures.get("fn.name", [])]
    assert "health" in names


def test_index_repository_detects_stack_and_ignores_noise(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "main.py").write_text(
        """
from fastapi import FastAPI

app = FastAPI()

class RatingIn:
    movie_id: int

@app.post("/ratings")
def add_rating(payload: RatingIn):
    return payload
""",
        encoding="utf-8",
    )
    (tmp_path / "openapi.json").write_text('{"openapi": "3.1.0", "paths": {}}', encoding="utf-8")

    venv_dir = tmp_path / ".venv"
    venv_dir.mkdir()
    (venv_dir / "ignored.py").write_text("def should_skip(): pass\n", encoding="utf-8")

    idx = index_repository(tmp_path)
    assert idx.detected_languages == ["python"]
    assert "fastapi" in idx.detected_frameworks
    assert len(idx.openapi_files) == 1
    assert [p.name for p in idx.source_files] == ["main.py"]

    symbol_names = {s.name for s in idx.symbols}
    assert "RatingIn" in symbol_names
    assert "add_rating" in symbol_names
    assert "should_skip" not in symbol_names