"""Deterministic breaking-change rules (HTTPX 0.27->0.28, Pydantic V1->V2)."""

from __future__ import annotations

from dataclasses import dataclass

from driftguard.analysis.ast_parser import ParsedFile
from driftguard.models import BreakingChangeFinding, Severity


@dataclass(slots=True, frozen=True)
class BreakingRule:
    rule_id: str
    package: str
    from_version: str
    to_version: str
    severity: Severity
    title: str
    description: str
    old_api: str
    new_api: str
    match_kind: str  # keyword_arg | method_call | decorator | base_class | attribute
    match_substrings: tuple[str, ...]
    auto_fixable: bool = True


BREAKING_RULES: list[BreakingRule] = [
    BreakingRule(
        rule_id="HTTPX-028-APP",
        package="httpx",
        from_version="0.27.0",
        to_version="0.28.0",
        severity="high",
        title="Removed app= shortcut on Client/AsyncClient",
        description="HTTPX 0.28.0 removed app= in favor of transport=httpx.ASGITransport(app=...).",
        old_api="AsyncClient(app=...)",
        new_api="AsyncClient(transport=ASGITransport(app=...))",
        match_kind="keyword_arg",
        match_substrings=("AsyncClient(app=)", "Client(app=)"),
    ),
    BreakingRule(
        rule_id="HTTPX-028-PROXIES",
        package="httpx",
        from_version="0.27.0",
        to_version="0.28.0",
        severity="high",
        title="Removed proxies= argument",
        description="HTTPX 0.28.0 removed proxies=; use proxy= for a single proxy URL or mounts=.",
        old_api="Client(proxies=...)",
        new_api="Client(proxy=...)",
        match_kind="keyword_arg",
        match_substrings=("AsyncClient(proxies=)", "Client(proxies=)", "httpx.get(proxies=)", "httpx.post(proxies=)"),
    ),
    BreakingRule(
        rule_id="PYD-V2-PARSE-OBJ",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="high",
        title="Removed parse_obj() in Pydantic V2",
        description="Use Model.model_validate(data) instead of Model.parse_obj(data).",
        old_api=".parse_obj(",
        new_api=".model_validate(",
        match_kind="method_call",
        match_substrings=(".parse_obj",),
    ),
    BreakingRule(
        rule_id="PYD-V2-PARSE-RAW",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="high",
        title="Removed parse_raw() in Pydantic V2",
        description="Use Model.model_validate_json(raw) instead of Model.parse_raw(raw).",
        old_api=".parse_raw(",
        new_api=".model_validate_json(",
        match_kind="method_call",
        match_substrings=(".parse_raw",),
    ),
    BreakingRule(
        rule_id="PYD-V2-DICT",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="medium",
        title="Deprecated .dict() in Pydantic V2",
        description="Use model.model_dump() instead of model.dict().",
        old_api=".dict(",
        new_api=".model_dump(",
        match_kind="method_call",
        match_substrings=(".dict",),
    ),
    BreakingRule(
        rule_id="PYD-V2-JSON",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="medium",
        title="Deprecated .json() in Pydantic V2",
        description="Use model.model_dump_json() instead of model.json().",
        old_api=".json(",
        new_api=".model_dump_json(",
        match_kind="method_call",
        match_substrings=(".json",),
    ),
    BreakingRule(
        rule_id="PYD-V2-VALIDATOR",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="high",
        title="Replaced @validator with @field_validator",
        description="Pydantic V2 replaces @validator with @field_validator.",
        old_api="@validator",
        new_api="@field_validator",
        match_kind="decorator",
        match_substrings=("validator",),
    ),
    BreakingRule(
        rule_id="PYD-V2-FIELD-REGEX",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="high",
        title="Removed Field(..., regex=) in Pydantic V2",
        description="Use Field(..., pattern=...) instead of regex=.",
        old_api="Field(regex=...)",
        new_api="Field(pattern=...)",
        match_kind="keyword_arg",
        match_substrings=("Field(regex=)",),
    ),
    BreakingRule(
        rule_id="PYD-V2-FIELDS-ATTR",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="medium",
        title="Deprecated __fields__ attribute",
        description="Use model_fields instead of __fields__.",
        old_api=".__fields__",
        new_api=".model_fields",
        match_kind="attribute",
        match_substrings=("__fields__",),
    ),
    BreakingRule(
        rule_id="FASTAPI-ON-EVENT",
        package="fastapi",
        from_version="0.90.0",
        to_version="0.115.0",
        severity="medium",
        title="Deprecated @app.on_event('startup'/'shutdown')",
        description="FastAPI recommends @asynccontextmanager lifespan(app) instead of @app.on_event.",
        old_api="@app.on_event",
        new_api="FastAPI(lifespan=lifespan)",
        match_kind="decorator",
        match_substrings=("on_event",),
        auto_fixable=True,
    ),
    BreakingRule(
        rule_id="PYD-V2-ROOT-VALIDATOR",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="high",
        title="Replaced @root_validator with @model_validator",
        description="Pydantic V2 replaces @root_validator with @model_validator(mode='before'/'after').",
        old_api="@root_validator",
        new_api="@model_validator",
        match_kind="decorator",
        match_substrings=("root_validator",),
        auto_fixable=True,
    ),
    BreakingRule(
        rule_id="FASTAPI-PARAM-REGEX",
        package="fastapi",
        from_version="0.95.0",
        to_version="0.115.0",
        severity="high",
        title="Deprecated regex= in Query/Path/Body/Header",
        description="Use pattern= instead of regex= to align with Pydantic V2.",
        old_api="Query(regex=...)",
        new_api="Query(pattern=...)",
        match_kind="keyword_arg",
        match_substrings=("Query(regex=)", "Path(regex=)", "Body(regex=)", "Header(regex=)"),
    ),
    BreakingRule(
        rule_id="PANDAS-2-APPEND",
        package="pandas",
        from_version="1.5.0",
        to_version="2.0.0",
        severity="high",
        title="Removed DataFrame.append() / Series.append()",
        description="Pandas 2.0 removed .append(); collect rows in a list or use pd.concat().",
        old_api=".append(",
        new_api="pd.concat([...])",
        match_kind="method_call",
        match_substrings=(".append",),
        auto_fixable=False,
    ),
    BreakingRule(
        rule_id="PANDAS-2-ITERITEMS",
        package="pandas",
        from_version="1.5.0",
        to_version="2.0.0",
        severity="high",
        title="Removed DataFrame.iteritems() / Series.iteritems()",
        description="Pandas 2.0 removed .iteritems(); use .items() instead.",
        old_api=".iteritems(",
        new_api=".items(",
        match_kind="method_call",
        match_substrings=(".iteritems",),
    ),
    BreakingRule(
        rule_id="LC-03-CHATOPENAI-IMPORT",
        package="langchain",
        from_version="0.1.0",
        to_version="0.3.0",
        severity="high",
        title="Moved ChatOpenAI import to langchain_openai",
        description="LangChain 0.2/0.3 decouples provider integrations into standalone packages (langchain_openai).",
        old_api="langchain.chat_models.ChatOpenAI",
        new_api="langchain_openai.ChatOpenAI",
        match_kind="import",
        match_substrings=("langchain.chat_models.ChatOpenAI", "langchain_community.chat_models.ChatOpenAI"),
    ),
    BreakingRule(
        rule_id="PYD-V2-SCHEMA",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="medium",
        title="Deprecated .schema() in Pydantic V2",
        description="Use Model.model_json_schema() instead of Model.schema().",
        old_api=".schema(",
        new_api=".model_json_schema(",
        match_kind="method_call",
        match_substrings=(".schema",),
    ),
    BreakingRule(
        rule_id="PYD-V2-CONSTRUCT",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="medium",
        title="Deprecated .construct() in Pydantic V2",
        description="Use Model.model_construct() instead of Model.construct().",
        old_api=".construct(",
        new_api=".model_construct(",
        match_kind="method_call",
        match_substrings=(".construct",),
    ),
    BreakingRule(
        rule_id="PYD-V2-V1-BRIDGE",
        package="pydantic",
        from_version="1.10.0",
        to_version="2.0.0",
        severity="medium",
        title="Legacy pydantic.v1 compatibility bridge import",
        description="Migrate from pydantic.v1 to native Pydantic V2 APIs.",
        old_api="from pydantic.v1 import ...",
        new_api="from pydantic import ...",
        match_kind="import",
        match_substrings=("pydantic.v1",),
        auto_fixable=False,
    ),
    BreakingRule(
        rule_id="LC-03-CHAIN-RUN",
        package="langchain",
        from_version="0.1.0",
        to_version="0.3.0",
        severity="medium",
        title="Deprecated legacy chain .run() in favor of LCEL .invoke()",
        description="Replace chain.run(...) with LCEL chain.invoke({...}).",
        old_api=".run(",
        new_api=".invoke(",
        match_kind="method_call",
        match_substrings=(".run",),
        auto_fixable=False,
    ),
    BreakingRule(
        rule_id="NUMPY-2-DEPRECATED-ALIAS",
        package="numpy",
        from_version="1.23.0",
        to_version="2.0.0",
        severity="high",
        title="Removed NumPy scalar type aliases (np.float/np.int/np.bool/np.object/np.complex)",
        description="NumPy 1.24/2.0 removed np.float, np.int, np.bool, np.object, np.complex. Use Python builtins or explicit dtypes (np.float64).",
        old_api="np.float / np.int / np.bool",
        new_api="float / int / bool",
        match_kind="attribute",
        match_substrings=("np.float", "np.int", "np.bool", "np.object", "np.complex"),
    ),
    BreakingRule(
        rule_id="SA-20-DECLARATIVE-BASE",
        package="sqlalchemy",
        from_version="1.4.0",
        to_version="2.0.0",
        severity="medium",
        title="Legacy sqlalchemy.ext.declarative.declarative_base()",
        description="SQLAlchemy 2.0 recommends class Base(DeclarativeBase): from sqlalchemy.orm.",
        old_api="declarative_base()",
        new_api="class Base(DeclarativeBase)",
        match_kind="import",
        match_substrings=("sqlalchemy.ext.declarative.declarative_base",),
        auto_fixable=True,
    ),
    BreakingRule(
        rule_id="SA-20-SESSION-QUERY",
        package="sqlalchemy",
        from_version="1.4.0",
        to_version="2.0.0",
        severity="medium",
        title="Legacy SQLAlchemy 1.x session.query() API",
        description="SQLAlchemy 2.0 replaces legacy session.query(Model) with select() statements via session.scalars(select(Model)).",
        old_api="session.query(Model).all()",
        new_api="session.scalars(select(Model)).all()",
        match_kind="method_call",
        match_substrings=(".query",),
        auto_fixable=True,
    ),
]


def detect_breaking_changes(
    parsed_files: list[ParsedFile], package: str
) -> list[BreakingChangeFinding]:
    """Match deterministic breaking-change rules against AST-parsed repository usages."""
    pkg = package.lower()
    active_rules = [r for r in BREAKING_RULES if r.package == pkg]
    findings: list[BreakingChangeFinding] = []
    seen: set[tuple[str, str, int]] = set()

    for pf in parsed_files:
        uses_pkg = any(imp.lstrip(".").split(".")[0].lower() == pkg for imp in pf.imports)
        # Skip unrelated files for noisy method names like .dict/.json
        for usage in pf.usages:
            for rule in active_rules:
                if usage.kind != rule.match_kind:
                    continue
                if rule.rule_id in {"PYD-V2-DICT", "PYD-V2-JSON", "PYD-V2-SCHEMA", "PYD-V2-CONSTRUCT", "PANDAS-2-APPEND", "PANDAS-2-ITERITEMS", "LC-03-CHAIN-RUN"} and not uses_pkg and "model" not in usage.symbol.lower():
                    continue
                if rule.rule_id == "LC-03-CHATOPENAI-IMPORT" and "ChatOpenAI" not in usage.symbol:
                    continue
                if rule.rule_id == "NUMPY-2-DEPRECATED-ALIAS":
                    # Only exact removed aliases (not np.float64 / np.int32!)
                    if usage.symbol not in {"np.float", "np.int", "np.bool", "np.object", "np.complex", "numpy.float", "numpy.int", "numpy.bool", "numpy.object", "numpy.complex"}:
                        continue
                if rule.rule_id == "PYD-V2-VALIDATOR" and "field_validator" in usage.symbol:
                    continue
                if not uses_pkg and pkg == "httpx" and "httpx" not in usage.symbol.lower():
                    # Still allow imported AsyncClient/Client if symbol directly matches
                    if not usage.symbol.startswith(("AsyncClient(", "Client(")):
                        continue
                if rule.rule_id == "PYD-V2-VALIDATOR" and usage.symbol.split(".")[-1] != "validator":
                    continue
                if rule.rule_id == "SA-20-SESSION-QUERY":
                    if not usage.symbol.endswith(".query"):
                        continue
                    if not uses_pkg and "session" not in usage.symbol.lower():
                        continue
                if any(sub in usage.symbol for sub in rule.match_substrings):
                    key = (rule.rule_id, pf.file_path, usage.line)
                    if key in seen:
                        continue
                    seen.add(key)
                    findings.append(
                        BreakingChangeFinding(
                            rule_id=rule.rule_id,
                            package=rule.package,
                            from_version=rule.from_version,
                            to_version=rule.to_version,
                            severity=rule.severity,
                            title=rule.title,
                            description=rule.description,
                            file_path=pf.file_path,
                            line=usage.line,
                            old_api=rule.old_api,
                            new_api=rule.new_api,
                            auto_fixable=rule.auto_fixable,
                        )
                    )
    return findings
