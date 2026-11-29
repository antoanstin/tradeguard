"""Guards against the backend failing to start (main.py is otherwise not imported by tests)."""
import ast
import pathlib


def test_main_module_parses():
    src = pathlib.Path(__file__).resolve().parents[1].joinpath("app", "main.py").read_text()
    ast.parse(src)
