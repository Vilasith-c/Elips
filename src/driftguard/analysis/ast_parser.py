"""Fast Python AST analyzer: imports, calls, kwargs, decorators, methods & Aider-style RepoMap."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from driftguard.models import SymbolUsage

SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", ".driftguard"}


@dataclass(slots=True)
class ParsedFile:
    file_path: str
    source: str
    lines: list[str]
    imports: list[str] = field(default_factory=list)
    local_imports: list[str] = field(default_factory=list)
    definitions: list[str] = field(default_factory=list)
    usages: list[SymbolUsage] = field(default_factory=list)
    parse_error: str | None = None


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


class _SymbolVisitor(ast.NodeVisitor):
    def __init__(self, file_path: str, lines: list[str]) -> None:
        self.file_path = file_path
        self.lines = lines
        self.imports: list[str] = []
        self.definitions: list[str] = []
        self.usages: list[SymbolUsage] = []
        self._func_stack: list[str] = []
        self._class_stack: list[str] = []

    def _snippet(self, lineno: int) -> str:
        if 1 <= lineno <= len(self.lines):
            return self.lines[lineno - 1].strip()
        return ""

    def _record(self, node: ast.AST, symbol: str, kind: str) -> None:
        lineno = getattr(node, "lineno", 1)
        col = getattr(node, "col_offset", 0)
        self.usages.append(
            SymbolUsage(
                file_path=self.file_path,
                line=lineno,
                col=col,
                symbol=symbol,
                kind=kind,  # type: ignore[arg-type]
                snippet=self._snippet(lineno),
                enclosing_function=self._func_stack[-1] if self._func_stack else None,
                enclosing_class=self._class_stack[-1] if self._class_stack else None,
            )
        )

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.append(alias.name)
            self._record(node, alias.name, "import")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        if node.level:
            mod = ("." * node.level) + mod
        if mod:
            self.imports.append(mod)
        for alias in node.names:
            full = f"{mod}.{alias.name}" if mod else alias.name
            self._record(node, full, "import")

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.definitions.append(f"class {node.name}")
        for dec in node.decorator_list:
            dname = _dotted_name(dec.func if isinstance(dec, ast.Call) else dec)
            if dname:
                self._record(dec, dname, "decorator")
        for base in node.bases:
            bname = _dotted_name(base)
            if bname:
                self._record(base, bname, "base_class")
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_func(node)

    def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        prefix = f"{self._class_stack[-1]}." if self._class_stack else ""
        self.definitions.append(f"def {prefix}{node.name}")
        for dec in node.decorator_list:
            dname = _dotted_name(dec.func if isinstance(dec, ast.Call) else dec)
            if dname:
                self._record(dec, dname, "decorator")
        self._func_stack.append(node.name)
        self.generic_visit(node)
        self._func_stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        cname = _dotted_name(node.func)
        if cname:
            kind = "method_call" if isinstance(node.func, ast.Attribute) else "call"
            self._record(node, cname, kind)
            for kw in node.keywords:
                if kw.arg:
                    self._record(kw, f"{cname}({kw.arg}=)", "keyword_arg")
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in {"__fields__", "__validators__", "float", "int", "bool", "object", "complex"}:
            dname = _dotted_name(node)
            if node.attr in {"__fields__", "__validators__"} or dname.startswith(("np.", "numpy.")):
                self._record(node, dname, "attribute")
        self.generic_visit(node)


def parse_python_file(path: Path, root: Path) -> ParsedFile:
    rel = path.relative_to(root).as_posix()
    source = path.read_text(encoding="utf-8", errors="replace")
    lines = source.splitlines()
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        return ParsedFile(file_path=rel, source=source, lines=lines, parse_error=str(exc))
    visitor = _SymbolVisitor(rel, lines)
    visitor.visit(tree)
    return ParsedFile(
        file_path=rel,
        source=source,
        lines=lines,
        imports=sorted(set(visitor.imports)),
        definitions=visitor.definitions,
        usages=visitor.usages,
    )


def scan_repository(repo_path: Path) -> list[ParsedFile]:
    """Recursively parse all Python files inside a repository."""
    parsed: list[ParsedFile] = []
    root = repo_path.resolve()
    for path in sorted(repo_path.rglob("*.py")):
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        parsed.append(parse_python_file(path, repo_path))
    return parsed


def build_repo_map(parsed_files: list[ParsedFile], max_chars: int = 2400) -> str:
    """Compact Aider-style repository map suitable for shared-prefix LLM prompts."""
    chunks: list[str] = []
    total = 0
    for pf in parsed_files:
        header = f"{pf.file_path}:"
        defs = ", ".join(pf.definitions[:8]) if pf.definitions else "(module)"
        entry = f"{header} {defs}"
        if total + len(entry) + 1 > max_chars:
            chunks.append("... (truncated)")
            break
        chunks.append(entry)
        total += len(entry) + 1
    return "\n".join(chunks)
