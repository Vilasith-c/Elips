"""Scope-aware migration plans shared by detection and rewriting. Never import project code."""

from __future__ import annotations

import ast
from collections import Counter
from typing import NamedTuple

import libcst as c
from libcst.metadata import (
    BuiltinScope,
    ExpressionContext,
    ExpressionContextProvider,
    ParentNodeProvider,
    PositionProvider,
    QualifiedNameSource,
    ScopeProvider,
)


class PreparedMigration(NamedTuple):
    """Scoped to a single run and source snapshot, including its import bindings."""

    source: str
    package: str
    code: str
    events: tuple[tuple[str, int], ...]


JSON_OPTIONS = {"indent", "ensure_ascii", "sort_keys", "separators", "allow_nan"}
NUMPY = {
    "mat": "asmatrix",
    "float_": "float64",
    "complex_": "complex128",
    "Inf": "inf",
    "Infinity": "inf",
    "infty": "inf",
    "NaN": "nan",
    "NAN": "nan",
    "round_": "round",
    "product": "prod",
    "cumproduct": "cumprod",
    "unicode_": "str_",
    "string_": "bytes_",
    "alltrue": "all",
    "sometrue": "any",
    "row_stack": "vstack",
}
ALIASES = {"int", "float", "bool", "object", "complex"}
METHODS = {
    "parse_obj": ("model_validate", "PARSE-OBJ"),
    "parse_raw": ("model_validate_json", "PARSE-RAW"),
    "dict": ("model_dump", "DICT"),
    "json": ("model_dump", "JSON"),
    "schema": ("model_json_schema", "SCHEMA"),
    "construct": ("model_construct", "CONSTRUCT"),
    "from_orm": ("model_validate", "FROM-ORM"),
}


def _safe_import_insert_index(body: list[c.BaseStatement]) -> int:
    """Return index right after a module docstring and any `from __future__` imports."""
    idx = 0
    if body and isinstance(body[0], c.SimpleStatementLine) and len(body[0].body) == 1:
        expr = body[0].body[0]
        if isinstance(expr, c.Expr) and isinstance(
            expr.value, (c.SimpleString, c.ConcatenatedString)
        ):
            idx = 1
    while idx < len(body):
        stmt = body[idx]
        if (
            isinstance(stmt, c.SimpleStatementLine)
            and len(stmt.body) == 1
            and isinstance(stmt.body[0], c.ImportFrom)
            and isinstance(stmt.body[0].module, c.Name)
            and stmt.body[0].module.value == "__future__"
        ):
            idx += 1
            continue
        break
    return idx


class Plan(c.CSTTransformer):
    METADATA_DEPENDENCIES = (
        ScopeProvider,
        ParentNodeProvider,
        PositionProvider,
        ExpressionContextProvider,
    )

    def __init__(self):
        self.events = []
        self.review = []

    def hit(self, node, rule):
        self.events.append((rule, self.get_metadata(PositionProvider, node).start.line))

    def qualified(self, node):
        if not isinstance(node, (c.Name, c.Attribute)):
            return ""
        scope = self.get_metadata(ScopeProvider, node, None)
        if scope is None:
            return ""
        names = scope.get_qualified_names_for(node)
        if len(names) == 1:
            name = next(iter(names))
            if name.source == QualifiedNameSource.IMPORT:
                return name.name
        return ""

    def parent(self, node):
        return self.get_metadata(ParentNodeProvider, node, None)

    def load(self, node):
        return self.get_metadata(ExpressionContextProvider, node, None) == ExpressionContext.LOAD


class NumPyPlan(Plan):
    def visit_Module(self, node):
        stars = [
            s
            for line in node.body
            if isinstance((s := single(line)), c.ImportFrom) and isinstance(s.names, c.ImportStar)
        ]
        self.cast_names = set()
        self.numpy_star = (
            len(stars) == 1
            and not stars[0].relative
            and isinstance(stars[0].module, c.Name)
            and stars[0].module.value == "numpy"
        )

    def leave_Name(self, original_node, updated_node):
        n = original_node
        if (
            self.numpy_star
            and n.value in NUMPY
            and self.load(n)
            and not isinstance(self.parent(n), c.Attribute)
        ):
            scope = self.get_metadata(ScopeProvider, n, None)
            if scope is not None and not scope[n.value] and not scope[NUMPY[n.value]]:
                self.hit(n, "NUMPY-2-REMOVED")
                return updated_node.with_changes(value=NUMPY[n.value])
        return updated_node

    def cast_call(self, node):
        if not isinstance(node, c.Call) or not isinstance(node.func, c.Subscript):
            return False
        f = node.func
        return (
            len(f.slice) == 1
            and isinstance(f.slice[0].slice, c.Index)
            and len(node.args) == 1
            and not node.args[0].keyword
            and not node.args[0].star
            and isinstance(f.slice[0].slice.value, (c.SimpleString, c.Name, c.Attribute))
        )

    def leave_Call(self, original_node, updated_node):
        f = original_node.func
        if (
            self.cast_call(original_node)
            and self.qualified(f.value) == "numpy.cast"
            and (isinstance(f.value, c.Attribute) or f.value in self.cast_names)
        ):
            self.hit(f, "NUMPY-2-REMOVED")
            dtype = updated_node.func.slice[0].slice.value
            return updated_node.with_changes(
                func=f.value.with_changes(attr=c.Name("asarray"))
                if isinstance(f.value, c.Attribute)
                else f.value,
                args=[*updated_node.args, c.Arg(dtype, keyword=c.Name("dtype"))],
            )
        if isinstance(f, c.Attribute) and f.attr.value == "ptp":
            array = f.value
            if isinstance(array, c.Name):
                scope = self.get_metadata(ScopeProvider, array)
                bindings = list(scope[array.value])
                if len(bindings) == 1 and isinstance(getattr(bindings[0], "node", None), c.Name):
                    target = self.parent(bindings[0].node)
                    if isinstance(target, c.AssignTarget):
                        array = self.parent(target).value
            if (
                isinstance(array, c.Call)
                and isinstance(array.func, c.Attribute)
                and isinstance(array.func.value, c.Name)
                and self.qualified(array.func)
                in {
                    "numpy.array",
                    "numpy.asarray",
                    "numpy.arange",
                    "numpy.zeros",
                    "numpy.ones",
                    "numpy.linspace",
                }
                and self.get_metadata(ScopeProvider, f).get_qualified_names_for(
                    array.func.value.value
                )
                == self.get_metadata(ScopeProvider, array.func.value).get_qualified_names_for(
                    array.func.value
                )
            ):
                self.hit(f, "NUMPY-2-REMOVED")
                return updated_node.with_changes(
                    func=array.func.with_changes(attr=c.Name("ptp")),
                    args=[c.Arg(updated_node.func.value), *updated_node.args],
                )
        return updated_node

    def leave_Attribute(self, original_node, updated_node):
        n = original_node
        attr = n.attr.value
        if not self.load(n) or self.qualified(n) != "numpy." + attr:
            return updated_node
        if attr in {"NINF", "PINF"}:
            self.hit(n, "NUMPY-2-REMOVED")
            inf = updated_node.with_changes(attr=c.Name("inf"))
            if attr == "NINF":
                return c.UnaryOperation(c.Minus(), inf, lpar=[c.LeftParen()], rpar=[c.RightParen()])
            return inf
        if attr in ALIASES:
            scope = self.get_metadata(ScopeProvider, n)
            if any(not isinstance(a.scope, BuiltinScope) for a in scope[attr]):
                return updated_node
            self.hit(n, "NUMPY-2-DEPRECATED-ALIAS")
            return c.Name(attr, lpar=n.lpar, rpar=n.rpar)
        if attr in NUMPY:
            self.hit(n, "NUMPY-2-REMOVED")
            return updated_node.with_changes(attr=c.Name(NUMPY[attr]))
        return updated_node

    def leave_ImportFrom(self, original_node, updated_node):
        n = original_node
        if (
            n.relative
            or not isinstance(n.module, c.Name)
            or n.module.value != "numpy"
            or isinstance(n.names, c.ImportStar)
        ):
            return updated_node
        if all(alias.name.value in ALIASES for alias in n.names):
            self.hit(n, "NUMPY-2-DEPRECATED-ALIAS")
            return updated_node.with_changes(module=c.Name("builtins"))
        names = []
        builtins = []
        for alias in n.names:
            old = alias.name.value
            if old in ALIASES:
                self.hit(alias, "NUMPY-2-DEPRECATED-ALIAS")
                builtins.append(alias.with_changes(comma=c.MaybeSentinel.DEFAULT))
                continue
            if old == "cast":
                local = alias.asname.name.value if alias.asname else old
                assignments = list(self.get_metadata(ScopeProvider, n)[local])
                if len(assignments) == 1:
                    refs = [ref.node for ref in assignments[0].references]
                    if refs and all(
                        isinstance(self.parent(r), c.Subscript)
                        and self.parent(r).value is r
                        and self.cast_call(self.parent(self.parent(r)))
                        for r in refs
                    ):
                        self.cast_names.update(refs)
                        alias = alias.with_changes(
                            name=c.Name("asarray"), asname=alias.asname or c.AsName(c.Name(old))
                        )
                        self.hit(n, "NUMPY-2-REMOVED")

            if old in NUMPY:
                self.hit(alias, "NUMPY-2-REMOVED")
                alias = alias.with_changes(
                    name=c.Name(NUMPY[old]), asname=alias.asname or c.AsName(c.Name(old))
                )
            names.append(alias)
        if builtins:
            if not n.lpar:
                names[-1] = names[-1].with_changes(comma=c.MaybeSentinel.DEFAULT)
            return c.FlattenSentinel(
                [
                    c.ImportFrom(module=c.Name("builtins"), names=builtins),
                    updated_node.with_changes(names=names),
                ]
            )
        return updated_node.with_changes(names=names)


def single(stmt):
    if isinstance(stmt, c.SimpleStatementLine) and len(stmt.body) == 1:
        return stmt.body[0]
    return None


class PydanticPlan(Plan):
    def __init__(self, imported=None):
        super().__init__()
        self.imported = imported or {}
        self.models = set(self.imported.values())
        self.exports = {}
        self.overrides = {model: model for model in self.imported.values()}
        self.factories = {}
        self.root_fields = {}
        self.roots = set()
        self.imports = set()
        self.validators = set()
        self.keep_validator = False
        self.item_checks = {}
        self.converted = set()

    def binding(self, name):
        if self.imported and isinstance(name, (c.Name, c.Attribute)):
            imported = self.imported.get(self.qualified(name))
            if imported is not None:
                return imported
        if isinstance(name, c.Name):
            scope = self.get_metadata(ScopeProvider, name, None)
            if scope is not None:
                assignments = list(scope[name.value])
                if len(assignments) == 1:
                    return getattr(assignments[0], "node", None)
        return None

    def annotation_binding(self, expr):
        if (
            isinstance(expr, c.SimpleString)
            and isinstance(expr.evaluated_value, str)
            and expr.evaluated_value.isidentifier()
        ):
            scope = self.get_metadata(ScopeProvider, expr)
            bindings = list(scope[expr.evaluated_value])
            if len(bindings) == 1:
                target = getattr(bindings[0], "node", None)
                if target in self.models:
                    return target
                names = scope.get_qualified_names_for(expr.evaluated_value)
                if len(names) == 1:
                    return self.imported.get(next(iter(names)).name)
            return None
        return self.binding(expr)

    def _is_instance_method(self, fn: c.FunctionDef) -> bool:
        """True for plain instance methods and read-only @property / @cached_property descriptors."""
        if not fn.decorators:
            return True
        if len(fn.decorators) != 1:
            return False
        dec = fn.decorators[0].decorator
        if isinstance(dec, c.Name) and dec.value in {"property", "cached_property"}:
            return all(
                isinstance(a.scope, BuiltinScope)
                for a in self.get_metadata(ScopeProvider, dec)[dec.value]
            ) if dec.value == "property" else (
                self.qualified(dec) == "functools.cached_property"
            )
        if isinstance(dec, c.Attribute) and self.qualified(dec) == "functools.cached_property":
            return True
        return False

    def receiver(self, node):
        if isinstance(node, c.Call):
            func = node.func
            if isinstance(func, c.Attribute) and func.attr.value in {
                "parse_obj",
                "parse_raw",
                "construct",
                "from_orm",
                "model_validate",
                "model_construct",
                "model_validate_json",
            }:
                func = func.value
            bound = self.binding(func)
            if isinstance(node.func, c.Attribute) and node.func.attr.value in self.overrides.get(
                bound, ()
            ):
                return None
            return self.factories.get(bound, bound)
        binding = self.binding(node)
        if isinstance(binding, c.Param):
            params = self.parent(binding)
            fn = self.parent(params)
            if (
                isinstance(fn, c.FunctionDef)
                and params.params
                and binding is params.params[0]
                and self._is_instance_method(fn)
            ):
                cls = self.parent(self.parent(fn))
                if cls in self.models:
                    return cls
            if binding.annotation:
                return self.annotation_binding(binding.annotation.annotation)
        if isinstance(binding, c.Name):
            target = self.parent(binding)
            if isinstance(target, c.AssignTarget):
                assignment = self.parent(target)
                if isinstance(assignment, c.Assign) and isinstance(assignment.value, c.Call):
                    return self.receiver(assignment.value)
            if isinstance(target, c.AnnAssign) and isinstance(target.value, c.Call):
                return self.receiver(target.value)
        return binding

    def visit_ClassDef(self, node):
        if not any(
            self.qualified(b.value) == "pydantic.BaseModel" or self.binding(b.value) in self.models
            for b in node.bases
        ):
            return
        self.models.add(node)
        blocked = set(METHODS) if node.decorators else set()
        for base in node.bases:
            parent = self.binding(base.value)
            if parent in self.overrides:
                blocked.update(self.overrides[parent])
            elif self.qualified(base.value) != "pydantic.BaseModel":
                blocked.update(METHODS)
        for member in node.body.body:
            if isinstance(member, c.FunctionDef):
                blocked.add(member.name.value)
            assignment = single(member)
            if isinstance(assignment, c.Assign):
                blocked.update(
                    a.target.value for a in assignment.targets if isinstance(a.target, c.Name)
                )
        self.overrides[node] = frozenset(blocked)
        if (
            isinstance(self.parent(node), c.Module)
            and self.binding(node.name) is node
            and not node.decorators
        ):
            self.exports[node.name.value] = node
        for i, stmt in enumerate(node.body.body):
            field = single(stmt)
            if (
                isinstance(field, c.AnnAssign)
                and isinstance(field.target, c.Name)
                and field.target.value == "__root__"
            ):
                if (
                    len(node.bases) == 1
                    and field.value is None
                    and not node.keywords
                    and all(
                        j == i
                        or isinstance(other, c.FunctionDef)
                        or isinstance(single(other), c.Expr)
                        for j, other in enumerate(node.body.body)
                    )
                ):
                    self.roots.add(node)
                    self.root_fields[node] = i
                else:
                    self.manual(field)

    def in_model(self, node):
        line = self.parent(node)
        block = line if isinstance(line, c.SimpleStatementSuite) else self.parent(line)
        return self.parent(block) in self.models

    def nullable(self, expr):
        if isinstance(expr, c.SimpleString) and isinstance(expr.evaluated_value, str):
            try:
                tree = ast.parse(expr.evaluated_value, mode="eval").body
            except (SyntaxError, ValueError, RecursionError):
                return False
            scope = self.get_metadata(ScopeProvider, expr)

            def check(n):
                if isinstance(n, ast.Constant):
                    return n.value is None
                if isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
                    return check(n.left) or check(n.right)
                value = n.value if isinstance(n, ast.Subscript) else n
                if not isinstance(value, (ast.Name, ast.Attribute)):
                    return False
                names = scope.get_qualified_names_for(ast.unparse(value))
                if len(names) != 1:
                    return False
                q = next(iter(names)).name
                if not isinstance(n, ast.Subscript):
                    return q == "typing.Any"
                return q == "typing.Optional" or (
                    q == "typing.Union"
                    and isinstance(n.slice, ast.Tuple)
                    and any(check(item) for item in n.slice.elts)
                )

            return check(tree)
        if self.qualified(expr) == "typing.Any":
            return True
        if isinstance(expr, c.Subscript):
            q = self.qualified(expr.value)
            return q == "typing.Optional" or (
                q == "typing.Union"
                and any(
                    isinstance(s.slice, c.Index) and self.nullable(s.slice.value)
                    for s in expr.slice
                )
            )
        if isinstance(expr, c.BinaryOperation) and isinstance(expr.operator, c.BitOr):
            return self.nullable(expr.left) or self.nullable(expr.right)
        return isinstance(expr, c.Name) and expr.value == "None"

    def leave_AnnAssign(self, original_node, updated_node):
        n = original_node
        if (
            not self.in_model(n)
            or not isinstance(n.target, c.Name)
            or n.target.value.startswith("_")
        ):
            return updated_node
        if n.value is None and self.nullable(n.annotation.annotation):
            self.hit(n, "PYD-V2-DEFAULT")
            return updated_node.with_changes(value=c.Name("None"))
        if isinstance(n.value, c.Call) and self.qualified(n.value.func) == "pydantic.Field":
            args = n.value.args
            if (
                len(args) == 2
                and (args[0].keyword is None or args[0].keyword.value == "default")
                and not args[0].star
                and args[1].keyword
                and args[1].keyword.value == "const"
                and c.Name("True").deep_equals(args[1].value)
            ):
                value = args[0].value
                if (
                    isinstance(value, (c.Integer, c.SimpleString))
                    or isinstance(value, c.Name)
                    and value.value in {"True", "False", "None"}
                ):
                    self.hit(n, "PYD-V2-CONST")
                    self.imports.add(("typing", "Literal"))
                    literal = c.Subscript(c.Name("Literal"), [c.SubscriptElement(c.Index(value))])
                    typ = n.annotation.annotation
                    if (
                        isinstance(typ, c.Name)
                        and typ.value in {"int", "bool"}
                        and all(
                            isinstance(a.scope, BuiltinScope)
                            for a in self.get_metadata(ScopeProvider, typ)[typ.value]
                        )
                    ):
                        # V1 coerced the declared scalar before comparing it with the constant.
                        self.imports.update(
                            {
                                ("typing", "Annotated"),
                                ("pydantic", "BeforeValidator"),
                                ("pydantic", "TypeAdapter"),
                            }
                        )
                        check = c.parse_expression(
                            f"BeforeValidator(TypeAdapter({typ.value}).validate_python)"
                        )
                        literal = c.Subscript(
                            c.Name("Annotated"),
                            [
                                c.SubscriptElement(c.Index(literal)),
                                c.SubscriptElement(c.Index(check)),
                            ],
                        )
                    return updated_node.with_changes(
                        annotation=n.annotation.with_changes(annotation=literal), value=value
                    )
            if any(a.keyword and a.keyword.value == "const" for a in args):
                self.manual(n)
        return updated_node

    def leave_Call(self, original_node, updated_node):
        n = original_node
        func = n.func
        if self.qualified(func) == "pydantic.Field":
            args = []
            for a in updated_node.args:
                if a.keyword and a.keyword.value == "regex":
                    if not isinstance(a.value, c.SimpleString) or not isinstance(
                        a.value.evaluated_value, str
                    ):
                        self.manual(n)
                        return updated_node
                    # V1 used re.match. V2 searches, so anchor the whole alternation.
                    pattern = a.value.evaluated_value
                    if any(token in pattern for token in ("(?=", "(?!", "(?<=", "(?<!", "(?P=")):
                        self.manual(n)
                        return updated_node
                    self.hit(n, "PYD-V2-FIELD-REGEX")
                    a = a.with_changes(
                        keyword=c.Name("pattern"),
                        value=c.SimpleString(repr("^(?:" + pattern + ")")),
                    )
                args.append(a)
            return updated_node.with_changes(args=args)
        if self.binding(func) in self.roots:
            return updated_node.with_changes(
                args=[
                    a.with_changes(keyword=c.Name("root"))
                    if a.keyword and a.keyword.value == "__root__"
                    else a
                    for a in updated_node.args
                ]
            )
        if isinstance(func, c.Attribute) and func.attr.value in METHODS:
            model = self.receiver(func.value)
            if model in self.models and func.attr.value not in self.overrides[model]:
                new, rule = METHODS[func.attr.value]
                if func.attr.value in {"dict", "json"} and any(
                    a.star
                    or not a.keyword
                    or a.keyword.value
                    not in {
                        "include",
                        "exclude",
                        "by_alias",
                        "exclude_unset",
                        "exclude_defaults",
                        "exclude_none",
                        *JSON_OPTIONS,
                    }
                    for a in n.args
                ):
                    self.manual(n)
                    return updated_node
                if func.attr.value == "parse_raw" and (
                    len(n.args) != 1 or n.args[0].keyword or n.args[0].star
                ):
                    self.manual(n)
                    return updated_node
                if new in self.overrides[model]:
                    self.manual(n)
                    return updated_node
                if func.attr.value == "json":
                    if self.get_metadata(ScopeProvider, n)["dumps"] and self.get_metadata(
                        ScopeProvider, n
                    ).get_qualified_names_for("dumps") != {
                        c.metadata.QualifiedName("json.dumps", QualifiedNameSource.IMPORT)
                    }:
                        self.manual(n)
                        return updated_node
                    self.imports.add(("json", "dumps"))
                    self.hit(n, "PYD-V2-JSON")
                    options = [a for a in updated_node.args if a.keyword.value in JSON_OPTIONS]
                    fields = [a for a in updated_node.args if a.keyword.value not in JSON_OPTIONS]
                    dump = updated_node.with_changes(
                        func=updated_node.func.with_changes(attr=c.Name("model_dump")),
                        args=[c.Arg(c.SimpleString("'json'"), keyword=c.Name("mode")), *fields],
                    )
                    return c.Call(c.Name("dumps"), [c.Arg(dump), *options])
                self.hit(n, "PYD-V2-" + rule)
                return updated_node.with_changes(
                    func=updated_node.func.with_changes(attr=c.Name(new))
                )
        return updated_node

    def leave_Attribute(self, original_node, updated_node):
        n = original_node
        if self.load(n) and n.attr.value in {"__fields__", "__root__"}:
            model = self.receiver(n.value)
            if n.attr.value == "__fields__" and model in self.models:
                self.hit(n, "PYD-V2-FIELDS-ATTR")
                return updated_node.with_changes(attr=c.Name("model_fields"))
            if n.attr.value == "__root__" and model in self.roots:
                return updated_node.with_changes(attr=c.Name("root"))
        return updated_node

    def manual(self, n):
        self.review.append(("PYD-V2-REVIEW", self.get_metadata(PositionProvider, n).start.line))

    def item_field(self, fn, dec):
        """Restrict item conversion to a single list on an unambiguous module-level model."""
        model = self.parent(self.parent(fn))
        if (
            model not in self.models
            or not isinstance(self.parent(model), c.Module)
            or self.binding(model.name) is not model
            or len(fn.decorators) != 1
            or fn.asynchronous
            or len(fn.params.params) != 2
            or len(dec.args) != 2
            or any(a.star for a in dec.args)
            or dec.args[0].keyword
            or not isinstance(dec.args[0].value, c.SimpleString)
            or not dec.args[1].keyword
            or dec.args[1].keyword.value != "each_item"
            or not c.Name("True").deep_equals(dec.args[1].value)
        ):
            return None
        for i, line in enumerate(model.body.body):
            field = single(line)
            if (
                isinstance(field, c.AnnAssign)
                and isinstance(field.target, c.Name)
                and field.target.value == dec.args[0].value.evaluated_value
            ):
                typ = field.annotation.annotation
                if (
                    isinstance(typ, c.Subscript)
                    and len(typ.slice) == 1
                    and isinstance(typ.slice[0].slice, c.Index)
                    and (
                        self.qualified(typ.value) == "typing.List"
                        or isinstance(typ.value, c.Name)
                        and typ.value.value == "list"
                        and all(
                            isinstance(a.scope, BuiltinScope)
                            for a in self.get_metadata(ScopeProvider, typ.value)["list"]
                        )
                    )
                ):
                    return model, i
        return None

    def leave_FunctionDef(self, original_node, updated_node):
        if not original_node.decorators and not original_node.asynchronous:
            lines = original_node.body.body
            if lines and all(
                isinstance(single(line) or line, (c.Assign, c.AnnAssign, c.Expr))
                for line in lines[:-1]
            ):
                statement = single(lines[-1]) or lines[-1]
                if isinstance(statement, c.Return) and isinstance(
                    statement.value, (c.Call, c.Name)
                ):
                    model = self.receiver(statement.value)
                    if model in self.models:
                        self.factories[original_node] = model
        for i, d in enumerate(original_node.decorators):
            dec = d.decorator
            if not isinstance(dec, c.Call) or self.qualified(dec.func) not in {
                "pydantic.validator",
                "pydantic.root_validator",
            }:
                continue
            root = self.qualified(dec.func) == "pydantic.root_validator"
            item = None if root else self.item_field(original_node, dec)
            if item is not None:
                self.item_checks.setdefault(item, []).append(original_node.name.value)
                self.imports.update({("typing", "Annotated"), ("pydantic", "AfterValidator")})
                self.hit(dec, "PYD-V2-ITEM")
                self.converted.add(dec.func)
                return updated_node.with_changes(
                    decorators=[d.with_changes(decorator=c.Name("classmethod"))]
                )
            keywords = {a.keyword.value: a.value for a in dec.args if a.keyword}
            pre = keywords.get("pre", c.Name("False"))
            if (
                self.parent(self.parent(original_node)) not in self.models
                or set(keywords) - {"pre"}
                or not isinstance(pre, c.Name)
                or pre.value not in {"True", "False"}
                or (root and pre.value != "True")
                or any(a.star for a in dec.args)
                or len(original_node.params.params) != 2
            ):
                self.manual(dec)
                self.keep_validator = True
                continue
            name = "model_validator" if root else "field_validator"
            self.converted.add(dec.func)
            self.validators.add(name)
            self.hit(dec, "PYD-V2-ROOT-VALIDATOR" if root else "PYD-V2-VALIDATOR")
            args = [
                a.with_changes(
                    keyword=c.Name("mode"),
                    value=c.SimpleString("'before'" if pre.value == "True" else "'after'"),
                )
                if a.keyword
                else a
                for a in dec.args
            ]
            decorators = list(updated_node.decorators)
            decorators[i] = d.with_changes(decorator=dec.with_changes(func=c.Name(name), args=args))
            if not any(
                isinstance(x.decorator, c.Name) and x.decorator.value == "classmethod"
                for x in decorators
            ):
                decorators.append(c.Decorator(c.Name("classmethod")))
            updated_node = updated_node.with_changes(decorators=decorators)
        return updated_node

    def leave_ClassDef(self, original_node, updated_node):
        if original_node not in self.models:
            return updated_node
        if original_node in self.roots:
            self.hit(original_node, "PYD-V2-ROOT")
            self.imports.add(("pydantic", "RootModel"))
            index = self.root_fields[original_node]
            field = single(original_node.body.body[index])
            remaining = list(updated_node.body.body)
            remaining.pop(index)
            base = c.Subscript(
                c.Name("RootModel"), [c.SubscriptElement(c.Index(field.annotation.annotation))]
            )
            return updated_node.with_changes(
                bases=[c.Arg(base)],
                body=updated_node.body.with_changes(
                    body=remaining or [c.SimpleStatementLine([c.Pass()])]
                ),
            )
        mapping = {
            "orm_mode": "from_attributes",
            "allow_population_by_field_name": "populate_by_name",
            "schema_extra": "json_schema_extra",
            "anystr_strip_whitespace": "str_strip_whitespace",
        }
        body = list(updated_node.body.body)
        for i, line in enumerate(body):
            checks = self.item_checks.get((original_node, i))
            if checks:
                field = single(line)
                typ = field.annotation.annotation
                index = typ.slice[0].slice
                args = [c.SubscriptElement(c.Index(index.value))]
                for name in checks:
                    # Resolve the bound classmethod lazily, after the model class exists.
                    call = c.parse_expression(
                        f"AfterValidator(lambda value: {original_node.name.value}.{name}(value))"
                    )
                    args.append(c.SubscriptElement(c.Index(call)))
                inner = c.Subscript(c.Name("Annotated"), args)
                ann = typ.with_changes(
                    slice=[typ.slice[0].with_changes(slice=index.with_changes(value=inner))]
                )
                body[i] = line.with_changes(
                    body=[
                        field.with_changes(annotation=field.annotation.with_changes(annotation=ann))
                    ]
                )
        for i, s in enumerate(body):
            if not isinstance(s, c.ClassDef) or s.name.value != "Config" or s.bases or s.decorators:
                continue
            args = []
            for line in s.body.body:
                a = single(line)
                if (
                    not isinstance(a, c.Assign)
                    or len(a.targets) != 1
                    or not isinstance(a.targets[0].target, c.Name)
                ):
                    break
                key = a.targets[0].target.value
                if key not in mapping and key not in {
                    "extra",
                    "validate_assignment",
                    "use_enum_values",
                    "arbitrary_types_allowed",
                    "frozen",
                    "alias_generator",
                    "title",
                }:
                    self.manual(original_node.body.body[i])
                    break
                args.append(
                    c.Arg(
                        a.value,
                        keyword=c.Name(mapping.get(key, key)),
                        equal=c.AssignEqual(c.SimpleWhitespace(""), c.SimpleWhitespace("")),
                    )
                )
            else:
                if args:
                    self.hit(original_node.body.body[i], "PYD-V2-CONFIG-DICT")
                    self.imports.add(("pydantic", "ConfigDict"))
                    body[i] = c.SimpleStatementLine(
                        [
                            c.Assign(
                                [c.AssignTarget(c.Name("model_config"))],
                                c.Call(c.Name("ConfigDict"), args),
                            )
                        ],
                        leading_lines=s.leading_lines,
                    )
        return updated_node.with_changes(body=updated_node.body.with_changes(body=body))

    def leave_Module(self, original_node, updated_node):
        body = list(updated_node.body)
        needed = self.imports | {("pydantic", name) for name in self.validators}
        scope = self.get_metadata(ScopeProvider, original_node)
        for mod, name in needed:
            if any(
                not isinstance(a.node, c.ImportFrom)
                or not isinstance(a.node.module, c.Name)
                or a.node.module.value != mod
                or a.node.relative
                or isinstance(a.node.names, c.ImportStar)
                or not any(alias.name.value == name and not alias.asname for alias in a.node.names)
                for a in scope[name]
            ):
                self.events.clear()
                self.manual(original_node)
                return original_node
        for i, s in enumerate(body):
            imp = single(s)
            if (
                not isinstance(imp, c.ImportFrom)
                or imp.relative
                or not isinstance(imp.module, c.Name)
                or isinstance(imp.names, c.ImportStar)
            ):
                continue
            mod = imp.module.value
            names = list(imp.names)
            for j, a in enumerate(names):
                if a.asname:
                    continue
                old = a.name.value
                new = {"validator": "field_validator", "root_validator": "model_validator"}.get(old)
                if (
                    mod == "pydantic"
                    and new
                    and not self.keep_validator
                    and all(
                        ref.node in self.converted
                        for assignment in scope[old]
                        for ref in assignment.references
                    )
                    and (
                        new in self.validators
                        or old == "root_validator"
                        and not any(
                            x.references
                            for x in self.get_metadata(ScopeProvider, original_node)[old]
                        )
                    )
                ):
                    names[j] = a.with_changes(name=c.Name(new))
                    if old == "root_validator":
                        self.hit(original_node.body[i], "PYD-V2-ROOT-VALIDATOR")
                needed.discard((mod, names[j].name.value))
            if mod == "pydantic" and ("pydantic", "ConfigDict") in needed and not imp.lpar:
                names.append(c.ImportAlias(c.Name("ConfigDict")))
                needed.discard(("pydantic", "ConfigDict"))
            body[i] = s.with_changes(body=[imp.with_changes(names=names)])
        if needed:
            pos = _safe_import_insert_index(body)
            for mod, name in sorted(needed):
                body.insert(pos, c.parse_statement(f"from {mod} import {name}\n"))
        return updated_node.with_changes(body=body)


def needs_scope(file, package):
    """Cheap negative filter. Positive matches still require binding resolution."""
    if file.parse_error:
        return False
    if package == "numpy":
        return any(
            (
                isinstance(n, ast.Attribute)
                and n.attr in NUMPY.keys() | ALIASES | {"NINF", "PINF", "ptp", "cast"}
            )
            or (
                isinstance(n, ast.ImportFrom)
                and n.module == "numpy"
                and any(
                    a.name in NUMPY or a.name in ALIASES or a.name in {"*", "cast"} for a in n.names
                )
            )
            for n in ast.walk(ast.parse(file.source))
        )
    for node in ast.walk(ast.parse(file.source)):
        if isinstance(node, ast.Attribute) and node.attr in {
            *METHODS,
            "__root__",
            "__fields__",
            "validator",
            "root_validator",
        }:
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "pydantic"
            and any(a.name in {"validator", "root_validator"} for a in node.names)
        ):
            return True
        if isinstance(node, ast.keyword) and node.arg in {"regex", "const"}:
            return True
        if isinstance(node, ast.ClassDef) and node.name == "Config":
            return True
        if isinstance(node, ast.AnnAssign) and node.value is None:
            if isinstance(node.target, ast.Name) and node.target.id == "__root__":
                return True
            if isinstance(node.annotation, (ast.BinOp, ast.Constant)) or "typing" in file.imports:
                return True
    return False


def model_imports(parsed_files):
    """Index unambiguous top-level model definitions without importing user modules."""

    def module(path):
        return (
            path.removeprefix("src/")
            .removesuffix(".py")
            .replace("/", ".")
            .removesuffix(".__init__")
        )

    candidates = [p for p in parsed_files if p.imports and needs_scope(p, "pydantic")]
    if not candidates:
        return {}
    wanted = {imp.lstrip(".") for p in candidates for imp in p.imports}
    counts = Counter(module(p.file_path) for p in parsed_files)
    exports = {}
    for pf in parsed_files:
        mod = module(pf.file_path)
        if not any(
            mod == imp or mod.startswith(imp + ".") or mod.endswith("." + imp) for imp in wanted
        ):
            continue
        if (
            counts[mod] != 1
            or pf.parse_error
            or "pydantic" not in pf.imports
            or "BaseModel" not in pf.source
        ):
            continue
        plan = PydanticPlan()
        try:
            c.MetadataWrapper(c.parse_module(pf.source), unsafe_skip_copy=True).visit(plan)
        except (c.ParserSyntaxError, ValueError, RecursionError):
            continue
        for name, cls in plan.exports.items():
            if cls not in plan.roots:
                exports[f"{mod}.{name}"] = plan.overrides[cls]
    result = {}
    for pf in candidates:
        package = module(pf.file_path).rpartition(".")[0]
        imported = {}
        for imp in pf.imports:
            if imp.startswith(".."):
                continue
            path = package + imp if imp.startswith(".") else imp
            for key, cls in exports.items():
                if key.startswith(path + "."):
                    imported[imp + key[len(path) :]] = cls
        if imported:
            result[pf.file_path] = imported
    return result


def scoped_plan(source, package, imported=None):
    module = c.parse_module(source)
    plan = NumPyPlan() if package == "numpy" else PydanticPlan(imported)
    result = c.MetadataWrapper(module, unsafe_skip_copy=True).visit(plan)
    return result.code, plan.events, plan.review
