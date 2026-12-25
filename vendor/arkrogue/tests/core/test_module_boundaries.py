"""Keep lower-level packages independent of their callers."""

import ast
from importlib.util import resolve_name
from pathlib import Path
from unittest import TestCase


PACKAGE = Path(__file__).resolve().parents[2] / "src" / "arkrogue"
ALLOWED_IMPORTS = {
    "core": set(),
    "materials": {"core"},
    "spec": {"core"},
    "player": {"core"},
    "assets": {"core", "materials"},
}


def imported_modules(tree, package):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            if module == "arkrogue":
                for alias in node.names:
                    # The root package exposes the application through ArkRogue.
                    name = "app" if alias.name == "ArkRogue" else alias.name
                    yield node.lineno, f"arkrogue.{name}"
            else:
                yield node.lineno, module


class ModuleBoundaryTests(TestCase):
    def test_lower_level_packages_only_import_allowed_modules(self):
        violations = []
        for layer, allowed in ALLOWED_IMPORTS.items():
            for path in sorted((PACKAGE / layer).rglob("*.py")):
                relative = path.relative_to(PACKAGE.parent)
                package = ".".join(relative.parent.parts)
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for line, module in imported_modules(tree, package):
                    root, _, remainder = module.partition(".")
                    target = remainder.partition(".")[0]
                    if root == "arkrogue" and target != layer and target not in allowed:
                        violations.append(f"{relative}:{line} imports {module}")
        self.assertEqual(violations, [])
