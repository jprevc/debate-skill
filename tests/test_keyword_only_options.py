"""Every defaulted parameter in skills/ and tests/ is keyword-only.

Enforces the Rule "Optional parameters are keyword-only" in CODING_STANDARDS.md: a parameter
with a default comes after a bare `*`. Ruff has no rule for this, so the test walks the AST.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECKED_FOLDERS = ("skills", "tests")


def _function_name(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> str:
    """Returns the function's name, or "lambda" for a lambda."""
    return "lambda" if isinstance(node, ast.Lambda) else node.name


def find_positional_defaults(path: Path, root: Path) -> list[str]:
    """Returns "file:line function" for each function or lambda in the file with a defaulted positional parameter.

    :param path: the Python file to parse.
    :param root: the folder the reported file path is relative to.
    :returns: one entry per offending function; empty when every default is keyword-only.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    relative_path = path.relative_to(root).as_posix()
    return [
        f"{relative_path}:{node.lineno} {_function_name(node)}"
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and node.args.defaults
    ]


def test_defaulted_parameters_are_keyword_only() -> None:
    python_files = sorted(path for folder in CHECKED_FOLDERS for path in (REPO / folder).rglob("*.py"))
    assert python_files
    offenders = [offender for path in python_files for offender in find_positional_defaults(path, REPO)]
    assert offenders == [], "defaulted parameters must come after a bare *:\n" + "\n".join(offenders)


def test_keyword_only_defaults_pass_and_positional_defaults_are_named(tmp_path: Path) -> None:
    source = tmp_path / "sample.py"
    source.write_text(
        "def keyword_only(text, *, start_at=None):\n    pass\n\n"
        "async def positional(text, start_at=None):\n    pass\n\n"
        "pick = lambda name, *, directory='.': name\n"
        "pick_positional = lambda name, directory='.': name\n",
        encoding="utf-8",
    )
    assert find_positional_defaults(source, tmp_path) == ["sample.py:4 positional", "sample.py:8 lambda"]
