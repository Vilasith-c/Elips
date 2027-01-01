"""LibCST concrete syntax tree codemods (7 libraries, structural FastAPI lifespan rewrite!)."""

from __future__ import annotations

import ast
import difflib
from dataclasses import dataclass, field

import libcst as cst

from driftguard.analysis.scoped import PreparedMigration, _safe_import_insert_index, scoped_plan


def _call_name(func: cst.BaseExpression) -> str:
    if isinstance(func, cst.Name):
        return func.value
    if isinstance(func, cst.Attribute):
        return func.attr.value
    return ""


def _full_call_prefix(func: cst.BaseExpression) -> str | None:
    if isinstance(func, cst.Attribute) and isinstance(func.value, cst.Name):
        return func.value.value
    return None


def _tight_eq() -> cst.AssignEqual:
    return cst.AssignEqual(
        whitespace_before=cst.SimpleWhitespace(""),
        whitespace_after=cst.SimpleWhitespace(""),
    )


@dataclass
class Httpx028Transformer(cst.CSTTransformer):
    """Migrates HTTPX 0.27 -> 0.28: app= -> transport=ASGITransport(app=...), proxies= -> proxy=."""

    applied_rules: list[str] = field(default_factory=list)

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.BaseExpression:
        cname = _call_name(updated_node.func)
        if cname not in {"AsyncClient", "Client", "get", "post", "put", "delete", "request"}:
            return updated_node

        prefix = _full_call_prefix(updated_node.func)
        new_args: list[cst.Arg] = []
        changed = False

        for arg in updated_node.args:
            kw = arg.keyword.value if arg.keyword else None
            if kw == "app" and cname in {"AsyncClient", "Client"}:
                transport_cls: cst.BaseExpression = (
                    cst.Attribute(value=cst.Name(prefix), attr=cst.Name("ASGITransport"))
                    if prefix
                    else cst.Name("ASGITransport")
                )
                transport_call = cst.Call(
                    func=transport_cls,
                    args=[cst.Arg(keyword=cst.Name("app"), value=arg.value, equal=_tight_eq())],
                )
                new_args.append(arg.with_changes(keyword=cst.Name("transport"), value=transport_call))
                self.applied_rules.append("HTTPX-028-APP")
                changed = True
            elif kw == "proxies":
                val = arg.value
                if isinstance(val, cst.Dict) and len(val.elements) == 1:
                    first = val.elements[0]
                    if isinstance(first, cst.DictElement):
                        val = first.value
                new_args.append(arg.with_changes(keyword=cst.Name("proxy"), value=val))
                self.applied_rules.append("HTTPX-028-PROXIES")
                changed = True
            else:
                new_args.append(arg)

        return updated_node.with_changes(args=new_args) if changed else updated_node


def _extract_body_stmts(func: cst.FunctionDef) -> list[cst.BaseStatement]:
    """Normalize both indented blocks and single-line suites (`async def s(): pass`) to statements."""
    if isinstance(func.body, cst.IndentedBlock):
        return list(func.body.body)
    if isinstance(func.body, cst.SimpleStatementSuite):
        return [cst.SimpleStatementLine(body=list(func.body.body))]
    return []


def _extract_on_event_kind(func: cst.FunctionDef) -> tuple[str | None, str | None]:
    """Return (app_var, 'startup'|'shutdown') if function has a single @app.on_event(...) decorator."""
    for dec in func.decorators:
        d = dec.decorator
        if isinstance(d, cst.Call) and _call_name(d.func) == "on_event" and len(d.args) == 1:
            app_var = _full_call_prefix(d.func)
            arg0 = d.args[0].value
            if isinstance(arg0, cst.SimpleString):
                val = arg0.evaluated_value
                if val in {"startup", "shutdown"}:
                    return app_var, val
    return None, None


def _rewrite_on_event_block(
    stmts: list[cst.BaseStatement],
) -> tuple[list[cst.BaseStatement], bool]:
    """Rewrite a single startup/shutdown @app.on_event pair in a module or factory body."""
    startups: list[tuple[int, cst.FunctionDef, str]] = []
    shutdowns: list[tuple[int, cst.FunctionDef, str]] = []
    has_existing_lifespan = False

    for i, stmt in enumerate(stmts):
        if isinstance(stmt, cst.SimpleStatementLine):
            for inner in stmt.body:
                if (
                    isinstance(inner, cst.Assign)
                    and isinstance(inner.value, cst.Call)
                    and _call_name(inner.value.func) == "FastAPI"
                    and any(a.keyword and a.keyword.value == "lifespan" for a in inner.value.args)
                ):
                    has_existing_lifespan = True
        elif isinstance(stmt, cst.FunctionDef):
            if stmt.name.value == "lifespan":
                has_existing_lifespan = True
            app_var, kind = _extract_on_event_kind(stmt)
            if app_var and kind == "startup":
                startups.append((i, stmt, app_var))
            elif app_var and kind == "shutdown":
                shutdowns.append((i, stmt, app_var))

    if (not startups and not shutdowns) or has_existing_lifespan:
        return stmts, False
    # Safety: skip if multiple startup/shutdown hooks for same event (escalate to LLM/human)
    if len(startups) > 1 or len(shutdowns) > 1:
        return stmts, False

    app_name = startups[0][2] if startups else shutdowns[0][2]
    remove_indices = {idx for idx, _, _ in startups + shutdowns}
    insert_at = min(remove_indices)

    startup_body = _extract_body_stmts(startups[0][1]) if startups else []
    shutdown_body = _extract_body_stmts(shutdowns[0][1]) if shutdowns else []
    yield_stmt = cst.SimpleStatementLine(body=[cst.Expr(value=cst.Yield())])
    lifespan_stmts = startup_body + [yield_stmt] + shutdown_body

    lifespan_fn = cst.FunctionDef(
        name=cst.Name("lifespan"),
        params=cst.Parameters(
            params=[
                cst.Param(
                    name=cst.Name(app_name),
                    annotation=cst.Annotation(annotation=cst.Name("FastAPI")),
                )
            ]
        ),
        asynchronous=cst.Asynchronous(),
        decorators=[cst.Decorator(decorator=cst.Name("asynccontextmanager"))],
        body=cst.IndentedBlock(body=lifespan_stmts),
    )

    attached = False
    new_body: list[cst.BaseStatement] = []
    for i, stmt in enumerate(stmts):
        if i == insert_at:
            new_body.append(lifespan_fn)
        if i in remove_indices:
            continue
        if (
            isinstance(stmt, cst.SimpleStatementLine)
            and len(stmt.body) == 1
            and isinstance(stmt.body[0], cst.Assign)
        ):
            asn = stmt.body[0]
            if (
                len(asn.targets) == 1
                and isinstance(asn.targets[0].target, cst.Name)
                and asn.targets[0].target.value == app_name
                and isinstance(asn.value, cst.Call)
                and _call_name(asn.value.func) == "FastAPI"
            ):
                new_call = asn.value.with_changes(
                    args=list(asn.value.args)
                    + [cst.Arg(keyword=cst.Name("lifespan"), value=cst.Name("lifespan"), equal=_tight_eq())]
                )
                if not any(isinstance(b, cst.FunctionDef) and b.name.value == "lifespan" for b in new_body):
                    new_body.append(lifespan_fn)
                new_body.append(stmt.with_changes(body=[asn.with_changes(value=new_call)]))
                attached = True
                continue
        new_body.append(stmt)

    deduped: list[cst.BaseStatement] = []
    seen_ls = False
    for s in new_body:
        if isinstance(s, cst.FunctionDef) and s.name.value == "lifespan":
            if seen_ls:
                continue
            seen_ls = True
        deduped.append(s)

    if not attached and not any(isinstance(s, cst.FunctionDef) and s.name.value == "lifespan" for s in deduped):
        return stmts, False
    return deduped, True


@dataclass
class FastAPITransformer(cst.CSTTransformer):
    """Migrates Query/Path/Body(regex=->pattern=) AND @app.on_event('startup'/'shutdown') -> lifespan."""

    applied_rules: list[str] = field(default_factory=list)
    _needs_asynccontextmanager: bool = False

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.BaseExpression:
        if _call_name(updated_node.func) not in {"Query", "Path", "Body", "Header", "Cookie"}:
            return updated_node
        new_args = []
        changed = False
        for arg in updated_node.args:
            if arg.keyword and arg.keyword.value == "regex":
                new_args.append(arg.with_changes(keyword=cst.Name("pattern")))
                self.applied_rules.append("FASTAPI-PARAM-REGEX")
                changed = True
            else:
                new_args.append(arg)
        return updated_node.with_changes(args=new_args) if changed else updated_node

    def leave_FunctionDef(
        self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef
    ) -> cst.FunctionDef:
        """Support FastAPI app-factory functions (e.g. def create_app(): ... @app.on_event(...))."""
        if not isinstance(updated_node.body, cst.IndentedBlock):
            return updated_node
        new_stmts, changed = _rewrite_on_event_block(list(updated_node.body.body))
        if not changed:
            return updated_node
        self._needs_asynccontextmanager = True
        self.applied_rules.append("FASTAPI-ON-EVENT")
        return updated_node.with_changes(body=updated_node.body.with_changes(body=new_stmts))

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        """Structural AST codemod: synthesize @asynccontextmanager async def lifespan(app: FastAPI)."""
        has_asynccontextmanager = False
        for stmt in updated_node.body:
            if isinstance(stmt, cst.SimpleStatementLine):
                for inner in stmt.body:
                    if isinstance(inner, cst.ImportFrom) and inner.module and isinstance(inner.module, cst.Name):
                        if inner.module.value == "contextlib" and not isinstance(inner.names, cst.ImportStar):
                            if any(
                                isinstance(a.name, cst.Name) and a.name.value == "asynccontextmanager"
                                for a in inner.names
                            ):
                                has_asynccontextmanager = True

        deduped, changed = _rewrite_on_event_block(list(updated_node.body))
        if changed:
            self._needs_asynccontextmanager = True
            self.applied_rules.append("FASTAPI-ON-EVENT")

        if self._needs_asynccontextmanager and not has_asynccontextmanager:
            imp_stmt = cst.parse_statement("from contextlib import asynccontextmanager\n")
            deduped.insert(_safe_import_insert_index(deduped), imp_stmt)
            changed = True

        return updated_node.with_changes(body=deduped) if changed else updated_node


@dataclass
class Pandas2Transformer(cst.CSTTransformer):
    """Migrates Pandas 1.x .iteritems() -> .items() safely with LibCST."""

    applied_rules: list[str] = field(default_factory=list)

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.BaseExpression:
        func = updated_node.func
        if isinstance(func, cst.Attribute) and func.attr.value == "iteritems":
            self.applied_rules.append("PANDAS-2-ITERITEMS")
            return updated_node.with_changes(func=func.with_changes(attr=cst.Name("items")))
        return updated_node


@dataclass
class LangChainTransformer(cst.CSTTransformer):
    """Migrates legacy LangChain ChatOpenAI imports -> langchain_openai."""

    applied_rules: list[str] = field(default_factory=list)

    def leave_ImportFrom(
        self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom
    ) -> cst.BaseSmallStatement:
        if not updated_node.module or isinstance(updated_node.names, cst.ImportStar):
            return updated_node
        mod_parts: list[str] = []
        cur: cst.BaseExpression | None = updated_node.module
        while isinstance(cur, cst.Attribute):
            mod_parts.append(cur.attr.value)
            cur = cur.value
        if isinstance(cur, cst.Name):
            mod_parts.append(cur.value)
        mod_str = ".".join(reversed(mod_parts))
        imported = [a.name.value for a in updated_node.names if isinstance(a.name, cst.Name)]
        if mod_str in {"langchain.chat_models", "langchain_community.chat_models"} and "ChatOpenAI" in imported:
            self.applied_rules.append("LC-03-CHATOPENAI-IMPORT")
            return updated_node.with_changes(module=cst.Name("langchain_openai"))
        return updated_node


def _dotted_module_name(module: cst.BaseExpression | None) -> str:
    """Convert a LibCST ImportFrom.module expression to a dotted string."""
    if module is None:
        return ""
    parts: list[str] = []
    cur: cst.BaseExpression | None = module
    while isinstance(cur, cst.Attribute):
        parts.append(cur.attr.value)
        cur = cur.value
    if isinstance(cur, cst.Name):
        parts.append(cur.value)
    return ".".join(reversed(parts))


@dataclass
class SQLAlchemy2Transformer(cst.CSTTransformer):
    """Migrates SQLAlchemy 1.4 -> 2.0: declarative_base() -> DeclarativeBase and simple query().all()/.first()."""

    applied_rules: list[str] = field(default_factory=list)
    _needs_select_import: bool = False
    _needs_declarative_base_import: bool = False

    def leave_ImportFrom(
        self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom
    ) -> cst.BaseSmallStatement:
        if updated_node.relative or isinstance(updated_node.names, cst.ImportStar):
            return updated_node
        if _dotted_module_name(updated_node.module) != "sqlalchemy.ext.declarative":
            return updated_node

        has_decl_base = any(
            isinstance(a.name, cst.Name) and a.name.value == "declarative_base" and a.asname is None
            for a in updated_node.names
        )
        if not has_decl_base:
            return updated_node

        self.applied_rules.append("SA-20-DECLARATIVE-BASE")
        if len(updated_node.names) == 1:
            orm_mod = cst.Attribute(value=cst.Name("sqlalchemy"), attr=cst.Name("orm"))
            new_alias = updated_node.names[0].with_changes(name=cst.Name("DeclarativeBase"))
            return updated_node.with_changes(module=orm_mod, names=(new_alias,))

        remaining = [
            a
            for a in updated_node.names
            if not (isinstance(a.name, cst.Name) and a.name.value == "declarative_base" and a.asname is None)
        ]
        if remaining:
            remaining[-1] = remaining[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
        self._needs_declarative_base_import = True
        return updated_node.with_changes(names=tuple(remaining))

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.BaseStatement:
        if len(updated_node.body) != 1 or not isinstance(updated_node.body[0], cst.Assign):
            return updated_node
        asn = updated_node.body[0]
        if len(asn.targets) != 1 or not isinstance(asn.targets[0].target, cst.Name):
            return updated_node
        if (
            isinstance(asn.value, cst.Call)
            and isinstance(asn.value.func, cst.Name)
            and asn.value.func.value == "declarative_base"
            and len(asn.value.args) == 0
        ):
            base_name = asn.targets[0].target.value
            header = cst.TrailingWhitespace(
                whitespace=updated_node.trailing_whitespace.whitespace,
                comment=updated_node.trailing_whitespace.comment,
                newline=updated_node.trailing_whitespace.newline,
            )
            self._needs_declarative_base_import = True
            self.applied_rules.append("SA-20-DECLARATIVE-BASE")
            return cst.ClassDef(
                name=cst.Name(base_name),
                bases=[cst.Arg(value=cst.Name("DeclarativeBase"))],
                body=cst.IndentedBlock(
                    header=header,
                    body=[cst.SimpleStatementLine(body=[cst.Pass()])],
                ),
                leading_lines=updated_node.leading_lines,
            )
        return updated_node

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.BaseExpression:
        func = updated_node.func
        if not isinstance(func, cst.Attribute) or func.attr.value not in {"all", "first"}:
            return updated_node
        if updated_node.args:
            return updated_node
        inner = func.value
        if (
            not isinstance(inner, cst.Call)
            or not isinstance(inner.func, cst.Attribute)
            or inner.func.attr.value != "query"
        ):
            return updated_node
        if len(inner.args) != 1:
            return updated_node
        arg0 = inner.args[0]
        if arg0.keyword is not None or arg0.star != "":
            return updated_node
        if not isinstance(arg0.value, (cst.Name, cst.Attribute)):
            return updated_node

        select_call = cst.Call(
            func=cst.Name("select"),
            args=[cst.Arg(value=arg0.value)],
        )
        scalars_call = cst.Call(
            func=cst.Attribute(value=inner.func.value, attr=cst.Name("scalars")),
            args=[cst.Arg(value=select_call)],
        )
        self._needs_select_import = True
        self.applied_rules.append("SA-20-SESSION-QUERY")
        return updated_node.with_changes(func=func.with_changes(value=scalars_call))

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        if not self._needs_select_import and not self._needs_declarative_base_import:
            return updated_node

        has_select = False
        has_decl_base = False
        for stmt in updated_node.body:
            if not isinstance(stmt, cst.SimpleStatementLine):
                continue
            for inner in stmt.body:
                if (
                    isinstance(inner, cst.ImportFrom)
                    and not inner.relative
                    and not isinstance(inner.names, cst.ImportStar)
                ):
                    mod_name = _dotted_module_name(inner.module)
                    if mod_name == "sqlalchemy" and any(
                        isinstance(a.name, cst.Name) and a.name.value == "select" for a in inner.names
                    ):
                        has_select = True
                    elif mod_name == "sqlalchemy.orm" and any(
                        isinstance(a.name, cst.Name) and a.name.value == "DeclarativeBase"
                        for a in inner.names
                    ):
                        has_decl_base = True

        new_body = list(updated_node.body)
        insert_pos = _safe_import_insert_index(new_body)
        to_insert: list[cst.BaseStatement] = []
        if self._needs_select_import and not has_select:
            to_insert.append(cst.parse_statement("from sqlalchemy import select\n"))
        if self._needs_declarative_base_import and not has_decl_base:
            to_insert.append(cst.parse_statement("from sqlalchemy.orm import DeclarativeBase\n"))
        for offset, imp_stmt in enumerate(to_insert):
            new_body.insert(insert_pos + offset, imp_stmt)
        return updated_node.with_changes(body=new_body) if to_insert else updated_node


def make_unified_diff(file_path: str, original: str, updated: str) -> str:
    return "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a/{file_path}",
            tofile=f"b/{file_path}",
        )
    )


def apply_codemod(
    source: str, package: str, *, imported=None, prepared: PreparedMigration | None = None
) -> tuple[str, list[str], bool]:
    """Run LibCST codemod for a package and verify resulting Python AST validity."""
    pkg = package.lower()
    if pkg in {"numpy", "pydantic"}:
        try:
            if prepared is not None and prepared.source == source and prepared.package == pkg:
                code, events = prepared.code, prepared.events
            else:
                code, events, _ = scoped_plan(source, pkg, imported)
            compile(code, "<migration>", "exec", dont_inherit=True)
        except (SyntaxError, ValueError, RecursionError, cst.ParserSyntaxError):
            return source, [], False
        return code, sorted({rule for rule, _ in events}), True
    module = cst.parse_module(source)
    registry: dict[str, type[cst.CSTTransformer]] = {
        "httpx": Httpx028Transformer,
        "fastapi": FastAPITransformer,
        "pandas": Pandas2Transformer,
        "langchain": LangChainTransformer,
        "sqlalchemy": SQLAlchemy2Transformer,
    }
    cls = registry.get(pkg)
    if cls is None:
        return source, [], True

    tx = cls()
    new_module = module.visit(tx)
    new_code = new_module.code
    rules = sorted(set(getattr(tx, "applied_rules", [])))
    try:
        ast.parse(new_code)
        ast_ok = True
    except SyntaxError:
        ast_ok = False
    return new_code, rules, ast_ok
