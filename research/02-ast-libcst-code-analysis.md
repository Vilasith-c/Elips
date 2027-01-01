# Module 02 — Static Analysis, AST/CST, Codemods & Code Graphs

## Why Deterministic Analysis Must Lead
LLM-only migration agents waste tokens, hallucinate nonexistent call sites, and break formatting. Combining **deterministic parsing + API diffing + code-graph retrieval + CST codemods** narrows the problem to exact symbols and lines before an LLM is ever invoked.

---

## Core Tools & Repositories

### 2.1 Python `ast` (stdlib)
- Fast, zero-dependency, exact parse of Python 3.11 syntax.
- Best for: extracting imports (`import`/`from ... import`), call expressions, keyword arguments (`app=`, `proxies=`, `validator`), decorators, base classes (`BaseModel`), and line/col spans.
- Limitation: drops comments, whitespace, and exact formatting—do **not** use `ast.unparse()` for production diffs.

### 2.2 `LibCST` (`Instagram/LibCST`)
- **URL:** https://github.com/Instagram/LibCST
- Concrete Syntax Tree preserving every comment, blank line, quote style, and parenthesis, while exposing AST-like visitor/transformer APIs and metadata providers (scope, qualified names, parent nodes).
- Best for: **safe automated codemods** producing minimal, clean Git diffs.

### 2.3 `bump-pydantic` (`pydantic/bump-pydantic`)
- **URL:** https://github.com/pydantic/bump-pydantic
- Official Pydantic V1 → V2 migration tool built on **LibCST**!
- Automates rewrites like `.parse_obj()` → `.model_validate()`, `class Config:` → `model_config = ConfigDict(...)`, `@validator` → `@field_validator`, `.dict()` → `.model_dump()`.
- **Insight for DriftGuard AI:** Deterministic codemods handle the ~70–85% mechanical cases instantly with zero LLM cost; the LLM agent only handles ambiguous dynamic patterns, custom edge cases, and test-failure repairs!

### 2.4 `Griffe` (`mkdocstrings/griffe`)
- **URL:** https://github.com/mkdocstrings/griffe
- Static signature & public API extractor for Python packages.
- Built-in CLI: `griffe check --search src --format github <pkg>` compares two versions/tags and detects **removed symbols, changed parameter kinds/types, altered defaults, and breaking changes** directly from source code—even when release notes are incomplete!
- **Insight for DriftGuard AI:** Cross-check LLM-extracted release-note breaking changes against **deterministic Griffe-style API diffs** to crush hallucination / false-positive rates.

### 2.5 `Tree-sitter` & Incremental Code Graphs
- Language-agnostic, error-tolerant incremental parser. Handles multi-language repos and partially broken files during edits.
- **`tree-sitter-graph`** constructs structured symbol/reference graphs cleanly.

---

## Key Research Papers

### `RepoGraph` — *Enhancing AI Software Engineering with Repository-level Code Graph*
- **arXiv:** [`arXiv:2410.14684`](https://arxiv.org/abs/2410.14684) (Ouyang et al., Oct 2024)
- **Method:** Parses every file with Tree-sitter into line-level `def` (definitions) and `ref` (references/invocations), links them into a repo-wide directed graph, and retrieves compact **ego-graphs** around candidate symbols.
- **Finding:** Plugging RepoGraph into SWE-agent and baseline coding scaffolds substantially improves localization & resolve rates on SWE-bench.
- **Application in DriftGuard AI:** When a dependency API breaks (e.g., `httpx.AsyncClient`), build an ego-graph in `NetworkX` tracing **direct callers → transitive helper wrappers → pytest test suites** so Impact Analysis never misses downstream breakage.

### `Aider` Repo Map (Engineering Pattern)
- **URL:** https://aider.chat/docs/repomap.html
- Extracts definitions/references with Tree-sitter and ranks symbols with **PageRank** weighted toward mentioned files/symbols to fit a strict token budget.
- **Application in DriftGuard AI:** Compress large repositories into a high-signal architectural map inside the **shared prompt prefix** fed to `llama.blood`—keeping TTFT fast and token cost tiny.

---

## Relations to Other Modules
- Supplies exact `affected_api` symbols & file/line blast radius to **Module 04 (Hybrid RAG)** as lexical + graph-traversal seeds.
- Runs **deterministic LibCST codemods first** inside **Module 05 (Migration Agent)**, invoking LLMs only for unmapped patterns or failing tests.
- Feeds `affected_file` lists & call paths to **Module 06 (Evaluation)** for computing **Affected-File Recall**.
