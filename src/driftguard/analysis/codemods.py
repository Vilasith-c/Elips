"""LibCST concrete syntax tree codemods (7 libraries, structural FastAPI lifespan rewrite!)."""

from __future__ import annotations

import ast
import difflib
from dataclasses import dataclass, field

import libcst as cst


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


@dataclass
class PydanticV2Transformer(cst.CSTTransformer):
    """Migrates Pydantic V1 -> V2 APIs safely with LibCST (ConfigDict, pre=True->mode='before', etc.)."""

    applied_rules: list[str] = field(default_factory=list)
    _needs_config_dict_import: bool = False

    def leave_ImportFrom(
        self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom
    ) -> cst.BaseSmallStatement:
        if not updated_node.module or isinstance(updated_node.names, cst.ImportStar):
            return updated_node
        mod_name = updated_node.module.value if isinstance(updated_node.module, cst.Name) else ""
        if mod_name != "pydantic":
            return updated_node

        new_names: list[cst.ImportAlias] = []
        present: set[str] = set()
        changed = False
        for alias in updated_node.names:
            if isinstance(alias.name, cst.Name):
                n = alias.name.value
                if n == "validator":
                    new_names.append(alias.with_changes(name=cst.Name("field_validator")))
                    present.add("field_validator")
                    self.applied_rules.append("PYD-V2-VALIDATOR")
                    changed = True
                    continue
                if n == "root_validator":
                    new_names.append(alias.with_changes(name=cst.Name("model_validator")))
                    present.add("model_validator")
                    self.applied_rules.append("PYD-V2-ROOT-VALIDATOR")
                    changed = True
                    continue
                present.add(n)
            new_names.append(alias)
        return updated_node.with_changes(names=new_names) if changed else updated_node

    def leave_ClassDef(
        self, original_node: cst.ClassDef, updated_node: cst.ClassDef
    ) -> cst.BaseStatement:
        """Convert simple nested `class Config:` inside a model into `model_config = ConfigDict(...)`."""
        new_stmts: list[cst.BaseStatement] = []
        changed = False
        kv_map = {
            "orm_mode": "from_attributes",
            "allow_population_by_field_name": "populate_by_name",
            "schema_extra": "json_schema_extra",
            "anystr_strip_whitespace": "str_strip_whitespace",
        }
        for stmt in updated_node.body.body:
            if isinstance(stmt, cst.ClassDef) and stmt.name.value == "Config":
                args: list[cst.Arg] = []
                all_simple = True
                for inner in stmt.body.body:
                    if (
                        isinstance(inner, cst.SimpleStatementLine)
                        and len(inner.body) == 1
                        and isinstance(inner.body[0], cst.Assign)
                    ):
                        asn = inner.body[0]
                        if len(asn.targets) == 1 and isinstance(asn.targets[0].target, cst.Name):
                            k = asn.targets[0].target.value
                            mapped = kv_map.get(k, k)
                            args.append(
                                cst.Arg(keyword=cst.Name(mapped), value=asn.value, equal=_tight_eq())
                            )
                            continue
                    all_simple = False
                    break
                if all_simple and args:
                    new_assign = cst.SimpleStatementLine(
                        body=[
                            cst.Assign(
                                targets=[cst.AssignTarget(target=cst.Name("model_config"))],
                                value=cst.Call(func=cst.Name("ConfigDict"), args=args),
                            )
                        ]
                    )
                    new_stmts.append(new_assign)
                    self._needs_config_dict_import = True
                    self.applied_rules.append("PYD-V2-CONFIG-DICT")
                    changed = True
                    continue
            new_stmts.append(stmt)
        if changed and isinstance(updated_node.body, cst.IndentedBlock):
            return updated_node.with_changes(body=updated_node.body.with_changes(body=new_stmts))
        return updated_node

    def leave_FunctionDef(
        self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef
    ) -> cst.BaseStatement:
        """Convert @validator(..., pre=True) -> @field_validator(..., mode='before') + @classmethod."""
        has_fv = False
        has_cm = False
        new_decs: list[cst.Decorator] = []
        changed = False
        for dec_node in updated_node.decorators:
            dec = dec_node.decorator
            if isinstance(dec, cst.Name) and dec.value == "classmethod":
                has_cm = True
            if isinstance(dec, cst.Call) and _call_name(dec.func) in {"validator", "root_validator"}:
                old_name = _call_name(dec.func)
                new_fn_name = "field_validator" if old_name == "validator" else "model_validator"
                new_args: list[cst.Arg] = []
                for arg in dec.args:
                    if arg.keyword and arg.keyword.value == "pre":
                        is_true = isinstance(arg.value, cst.Name) and arg.value.value == "True"
                        mode_str = "'before'" if is_true else "'after'"
                        new_args.append(
                            arg.with_changes(
                                keyword=cst.Name("mode"),
                                value=cst.SimpleString(mode_str),
                                equal=_tight_eq(),
                            )
                        )
                    elif arg.keyword and arg.keyword.value == "skip_on_failure":
                        # Dropped in Pydantic V2 model_validator
                        continue
                    else:
                        new_args.append(arg)
                rule_id = "PYD-V2-VALIDATOR" if old_name == "validator" else "PYD-V2-ROOT-VALIDATOR"
                self.applied_rules.append(rule_id)
                has_fv = old_name == "validator"
                changed = True
                new_decs.append(
                    dec_node.with_changes(
                        decorator=dec.with_changes(func=cst.Name(new_fn_name), args=new_args)
                    )
                )
            else:
                new_decs.append(dec_node)

        if has_fv and not has_cm:
            new_decs.append(cst.Decorator(decorator=cst.Name("classmethod")))
            changed = True
        return updated_node.with_changes(decorators=new_decs) if changed else updated_node

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.BaseExpression:
        func = updated_node.func
        if isinstance(func, cst.Attribute):
            method_map = {
                "parse_obj": ("model_validate", "PYD-V2-PARSE-OBJ"),
                "parse_raw": ("model_validate_json", "PYD-V2-PARSE-RAW"),
                "dict": ("model_dump", "PYD-V2-DICT"),
                "json": ("model_dump_json", "PYD-V2-JSON"),
                "schema": ("model_json_schema", "PYD-V2-SCHEMA"),
                "construct": ("model_construct", "PYD-V2-CONSTRUCT"),
            }
            mname = func.attr.value
            if mname in method_map:
                new_name, rule_id = method_map[mname]
                self.applied_rules.append(rule_id)
                return updated_node.with_changes(func=func.with_changes(attr=cst.Name(new_name)))
        if _call_name(func) == "Field":
            new_args = []
            changed = False
            for arg in updated_node.args:
                if arg.keyword and arg.keyword.value == "regex":
                    new_args.append(arg.with_changes(keyword=cst.Name("pattern")))
                    self.applied_rules.append("PYD-V2-FIELD-REGEX")
                    changed = True
                else:
                    new_args.append(arg)
            if changed:
                return updated_node.with_changes(args=new_args)
        return updated_node

    def leave_Attribute(
        self, original_node: cst.Attribute, updated_node: cst.Attribute
    ) -> cst.BaseExpression:
        if updated_node.attr.value == "__fields__":
            self.applied_rules.append("PYD-V2-FIELDS-ATTR")
            return updated_node.with_changes(attr=cst.Name("model_fields"))
        return updated_node

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        """Ensure ConfigDict is imported when `class Config:` is rewritten to `model_config = ConfigDict(...)`."""
        if not self._needs_config_dict_import:
            return updated_node
        has_config_dict = False
        for stmt in updated_node.body:
            if isinstance(stmt, cst.SimpleStatementLine):
                for inner in stmt.body:
                    if (
                        isinstance(inner, cst.ImportFrom)
                        and inner.module
                        and isinstance(inner.module, cst.Name)
                        and inner.module.value == "pydantic"
                        and not isinstance(inner.names, cst.ImportStar)
                    ):
                        if any(
                            isinstance(a.name, cst.Name) and a.name.value == "ConfigDict"
                            for a in inner.names
                        ):
                            has_config_dict = True
        if has_config_dict:
            return updated_node

        new_body: list[cst.BaseStatement] = list(updated_node.body)
        inserted = False
        for idx, stmt in enumerate(new_body):
            if isinstance(stmt, cst.SimpleStatementLine) and len(stmt.body) == 1:
                inner = stmt.body[0]
                if (
                    isinstance(inner, cst.ImportFrom)
                    and inner.module
                    and isinstance(inner.module, cst.Name)
                    and inner.module.value == "pydantic"
                    and not isinstance(inner.names, cst.ImportStar)
                ):
                    names = list(inner.names)
                    if names and isinstance(names[-1].comma, cst.MaybeSentinel):
                        names[-1] = names[-1].with_changes(
                            comma=cst.Comma(whitespace_after=cst.SimpleWhitespace(" "))
                        )
                    names.append(cst.ImportAlias(name=cst.Name("ConfigDict")))
                    new_body[idx] = stmt.with_changes(body=[inner.with_changes(names=tuple(names))])
                    inserted = True
                    break
        if not inserted:
            imp_pos = _safe_import_insert_index(new_body)
            new_body.insert(imp_pos, cst.parse_statement("from pydantic import ConfigDict\n"))
        return updated_node.with_changes(body=new_body)


def _safe_import_insert_index(body: list[cst.BaseStatement]) -> int:
    """Return index right after a module docstring and any `from __future__` imports."""
    idx = 0
    if body and isinstance(body[0], cst.SimpleStatementLine) and len(body[0].body) == 1:
        expr = body[0].body[0]
        if isinstance(expr, cst.Expr) and isinstance(expr.value, (cst.SimpleString, cst.ConcatenatedString)):
            idx = 1
    while idx < len(body):
        stmt = body[idx]
        if (
            isinstance(stmt, cst.SimpleStatementLine)
            and len(stmt.body) == 1
            and isinstance(stmt.body[0], cst.ImportFrom)
            and isinstance(stmt.body[0].module, cst.Name)
            and stmt.body[0].module.value == "__future__"
        ):
            idx += 1
            continue
        break
    return idx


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


@dataclass
class FastAPITransformer(cst.CSTTransformer):
    """Migrates Query/Path/Body(regex=->pattern=) AND @app.on_event('startup'/'shutdown') -> lifespan."""

    applied_rules: list[str] = field(default_factory=list)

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

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        """Structural AST codemod: synthesize @asynccontextmanager async def lifespan(app: FastAPI)."""
        startups: list[tuple[int, cst.FunctionDef, str]] = []
        shutdowns: list[tuple[int, cst.FunctionDef, str]] = []
        has_asynccontextmanager = False
        has_existing_lifespan = False

        for i, stmt in enumerate(updated_node.body):
            if isinstance(stmt, cst.SimpleStatementLine):
                for inner in stmt.body:
                    if isinstance(inner, cst.ImportFrom) and inner.module and isinstance(inner.module, cst.Name):
                        if inner.module.value == "contextlib" and not isinstance(inner.names, cst.ImportStar):
                            if any(isinstance(a.name, cst.Name) and a.name.value == "asynccontextmanager" for a in inner.names):
                                has_asynccontextmanager = True
                    if isinstance(inner, cst.Assign) and isinstance(inner.value, cst.Call) and _call_name(inner.value.func) == "FastAPI":
                        if any(a.keyword and a.keyword.value == "lifespan" for a in inner.value.args):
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
            return updated_node
        # Safety: skip if multiple startup/shutdown hooks for same event (escalate to LLM/human)
        if len(startups) > 1 or len(shutdowns) > 1:
            return updated_node

        app_name = (startups[0][2] if startups else shutdowns[0][2])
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

        # Attach lifespan=lifespan to FastAPI(...) assignment matching app_name
        attached = False
        new_body: list[cst.BaseStatement] = []
        for i, stmt in enumerate(updated_node.body):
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
                    # Ensure lifespan is defined BEFORE FastAPI(lifespan=lifespan)
                    if not any(isinstance(b, cst.FunctionDef) and b.name.value == "lifespan" for b in new_body):
                        new_body.append(lifespan_fn)
                    new_body.append(stmt.with_changes(body=[asn.with_changes(value=new_call)]))
                    attached = True
                    continue
            new_body.append(stmt)

        # Remove duplicate lifespan if we inserted twice
        deduped: list[cst.BaseStatement] = []
        seen_ls = False
        for s in new_body:
            if isinstance(s, cst.FunctionDef) and s.name.value == "lifespan":
                if seen_ls:
                    continue
                seen_ls = True
            deduped.append(s)

        if not attached and not any(isinstance(s, cst.FunctionDef) and s.name.value == "lifespan" for s in deduped):
            return updated_node

        if not has_asynccontextmanager:
            imp_stmt = cst.parse_statement("from contextlib import asynccontextmanager\n")
            deduped.insert(_safe_import_insert_index(deduped), imp_stmt)

        self.applied_rules.append("FASTAPI-ON-EVENT")
        return updated_node.with_changes(body=deduped)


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


@dataclass
class NumPy2Transformer(cst.CSTTransformer):
    """Migrates removed NumPy aliases (np.float/np.int/np.bool/np.object/np.complex) -> builtins."""

    applied_rules: list[str] = field(default_factory=list)

    def leave_Attribute(
        self, original_node: cst.Attribute, updated_node: cst.Attribute
    ) -> cst.BaseExpression:
        alias_map = {"float": "float", "int": "int", "bool": "bool", "object": "object", "complex": "complex"}
        if (
            isinstance(updated_node.value, cst.Name)
            and updated_node.value.value in {"np", "numpy"}
            and updated_node.attr.value in alias_map
        ):
            self.applied_rules.append("NUMPY-2-DEPRECATED-ALIAS")
            return cst.Name(alias_map[updated_node.attr.value])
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


def apply_codemod(source: str, package: str) -> tuple[str, list[str], bool]:
    """Run LibCST codemod for a package and verify resulting Python AST validity."""
    pkg = package.lower()
    module = cst.parse_module(source)
    registry: dict[str, type[cst.CSTTransformer]] = {
        "httpx": Httpx028Transformer,
        "pydantic": PydanticV2Transformer,
        "fastapi": FastAPITransformer,
        "pandas": Pandas2Transformer,
        "langchain": LangChainTransformer,
        "numpy": NumPy2Transformer,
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
