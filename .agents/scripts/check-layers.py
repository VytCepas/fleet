#!/usr/bin/env python3
"""Fail on an import that crosses a layer boundary the repo has not allowed.

    check-layers.py [--config .agents/layers.toml]

The config lists ``[[layer]]`` tables (name, paths, may_import). A file under a
layer's paths may import its own layer and the layers in ``may_import``; an
import that resolves into any other layer is a finding. No config, or no
layers, is off (exit 0). Imports are resolved by path: ``app.api.x`` under the
roots ``.`` and ``src``; relative imports from the importing file's package.
Third-party and stdlib imports resolve to no layer and are never flagged.

Exit codes: 0 clean, 1 a finding (path:line each), 2 usage. Stdlib only.
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

_ROOTS = (Path(), Path("src"))


def _layer_of(path: Path, layers: list[dict]) -> str | None:
    for layer in layers:
        for base in layer["paths"]:
            if path == Path(base) or Path(base) in path.parents:
                return layer["name"]
    return None


def _targets(node: ast.stmt, file: Path) -> list[Path]:
    """Candidate repo paths a statement imports (before layer lookup)."""
    out: list[Path] = []
    if isinstance(node, ast.Import):
        out = [Path(*a.name.split(".")) for a in node.names]
    elif isinstance(node, ast.ImportFrom):
        parts = node.module.split(".") if node.module else []
        if node.level:
            base = file.parent
            for _ in range(node.level - 1):
                base = base.parent
            roots = [base]
        else:
            roots = [root for root in _ROOTS]
        for root in roots:
            out.append(root.joinpath(*parts))
            out.extend(root.joinpath(*parts, a.name) for a in node.names)
        return out
    return [root.joinpath(p) for p in out for root in _ROOTS]


def findings(root: Path, layers: list[dict]) -> list[str]:
    """Each disallowed cross-layer import, as ``path:line: message``."""
    allowed = {layer["name"]: set(layer.get("may_import", [])) for layer in layers}
    found: list[str] = []
    for layer in layers:
        for base in layer["paths"]:
            for file in sorted((root / base).rglob("*.py")):
                rel = file.relative_to(root)
                try:
                    tree = ast.parse(file.read_text(encoding="utf-8"))
                except SyntaxError as err:
                    found.append(f"{rel}:{err.lineno}: cannot parse ({err.msg}); not checked")
                    continue
                for node in ast.walk(tree):
                    if not isinstance(node, (ast.Import, ast.ImportFrom)):
                        continue
                    for target in _targets(node, rel):
                        dest = _layer_of(target, layers)
                        if dest and dest != layer["name"] and dest not in allowed[layer["name"]]:
                            found.append(
                                f"{rel}:{node.lineno}: layer '{layer['name']}' may not import "
                                f"layer '{dest}'. Move the shared code to a layer both may "
                                f"import, or depend on an interface the '{layer['name']}' "
                                f"layer owns."
                            )
                            break
    return found


def main(argv: list[str] | None = None) -> int:
    """Run the check; return its exit code."""
    import tomllib  # lazy: its import-sort section depends on the ruff target version

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.config is None:
        args.config = Path(".agents/layers.toml")  # absent default means off
    elif not args.config.exists():
        parser.error(f"no such config: {args.config}")
    if not args.config.exists():
        return 0
    layers = tomllib.loads(args.config.read_text(encoding="utf-8")).get("layer", [])
    if not layers:
        return 0
    result = findings(Path.cwd(), layers)
    for line in result:
        print(line)
    if result:
        print(f"layers: {len(result)} import(s) cross a layer boundary.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
