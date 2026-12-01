#!/usr/bin/env python3
"""Assert executable AST unchanged vs git HEAD for listed paths (docstring/comment-only edits)."""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path


class _StripDocstrings(ast.NodeTransformer):
    def visit_FunctionDef(self, node: ast.FunctionDef):
        node.body = [b for b in node.body if not isinstance(b, ast.Expr) or not isinstance(getattr(b, "value", None), ast.Constant)]
        if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
            node.body = node.body[1:]
        self.generic_visit(node)
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef):
        if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
            node.body = node.body[1:]
        self.generic_visit(node)
        return node

    def visit_Module(self, node: ast.Module):
        if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
            node.body = node.body[1:]
        self.generic_visit(node)
        return node


def dump_executable(source: str) -> str:
    tree = ast.parse(source)
    tree = _StripDocstrings().visit(tree)
    ast.fix_missing_locations(tree)
    return ast.dump(tree, include_attributes=False)


def main(argv: list[str]) -> int:
  if len(argv) < 2:
      print("usage: verify_ast_unchanged.py <file.py> ...", file=sys.stderr)
      return 2
  root = Path(__file__).resolve().parents[1]
  failed = False
  for rel in argv[1:]:
      path = root / rel
      if not path.is_file():
          print(f"missing: {rel}")
          failed = True
          continue
      old = subprocess.run(
          ["git", "show", f"HEAD:{rel}"],
          cwd=root,
          capture_output=True,
          text=True,
          check=False,
      )
      if old.returncode != 0:
          print(f"not in HEAD: {rel}")
          failed = True
          continue
      new_src = path.read_text(encoding="utf-8")
      if dump_executable(old.stdout) != dump_executable(new_src):
          print(f"AST mismatch (executable): {rel}")
          failed = True
      else:
          print(f"OK: {rel}")
  return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))