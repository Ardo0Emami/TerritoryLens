import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "tl_decision"
ALLOWED = {
    "dataclasses",
    "datetime",
    "enum",
    "collections",
    "typing",
    "hashlib",
    "json",
    "tl_decision",
}


@pytest.mark.parametrize("path", sorted(SRC.glob("*.py")), ids=lambda p: p.name)
def test_module_imports_only_stdlib_without_io_or_clock(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots = {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            roots = {(node.module or "").split(".")[0]}
        else:
            continue
        assert roots <= ALLOWED, (path.name, roots)
        assert not any(
            isinstance(n, ast.Attribute) and n.attr in {"now", "utcnow", "today"}
            for n in ast.walk(tree)
        )
