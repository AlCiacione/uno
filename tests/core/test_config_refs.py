"""Controllo trasversale AST: ogni riferimento a config.<attr> in uno/ deve esistere in uno.config."""
import ast
from pathlib import Path

from uno import config


def test_tutti_i_riferimenti_config_esistono():
    uno_dir = Path(config.__file__).resolve().parent
    mancanti: list[str] = []

    for py_file in sorted(uno_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rel = py_file.relative_to(uno_dir.parent)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "config":
                if not hasattr(config, node.attr):
                    mancanti.append(f"{rel}:{node.lineno} config.{node.attr}")
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.endswith("config"):
                for alias in node.names:
                    if alias.name != "*" and not hasattr(config, alias.name):
                        mancanti.append(f"{rel}:{node.lineno} from {node.module} import {alias.name}")

    assert not mancanti, "Riferimenti mancanti in uno/config.py:\n" + "\n".join(mancanti)
