"""Deterministic-first FSM migration workflow (Agentless + RepairAgent pattern)."""

from __future__ import annotations

import ast
import re
import time
from pathlib import Path

from driftguard.agents.sandbox import run_pytest_sandbox
from driftguard.analysis.api_rules import detect_breaking_changes
from driftguard.analysis.ast_parser import build_repo_map, scan_repository
from driftguard.analysis.codemods import apply_codemod, make_unified_diff
from driftguard.analysis.repo_graph import (
    build_dependency_graph,
    compute_blast_radius,
    topological_migration_order,
)
from driftguard.config import DriftGuardConfig
from driftguard.gateway.router import InferenceGateway
from driftguard.models import (
    FilePatch,
    ImpactReport,
    MigrationReport,
    TestRunResult,
)
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.security import detect_new_imports, scan_patch_security, wrap_untrusted_doc
from driftguard.telemetry import OTelTracer, new_id


def _extract_python_code_block(text: str) -> str | None:
    """Extract the first fenced Python block from an LLM response and validate syntax."""
    m = re.search(r"```(?:python|py)?\s*\n([\s\S]*?)```", text)
    if not m:
        return None
    candidate = m.group(1).strip() + "\n"
    try:
        ast.parse(candidate)
        return candidate
    except SyntaxError:
        return None


def _apply_targeted_repair(
    file_path: str, code: str, package: str, pytest_output: str
) -> tuple[str, bool, str]:
    """Bounded deterministic repair pass driven by pytest failure diagnostics."""
    pkg = package.lower()
    updated = code
    note = ""

    # HTTPX 0.28 compact JSON serialization breaks raw spaced JSON byte assertions
    if pkg == "httpx" and ("AssertionError" in pytest_output or "assert " in pytest_output):
        new_code = re.sub(
            r"""b'\{\s*"([^"]+)"\s*:\s*([^}]+?)\s*\}'""",
            lambda m: f"""b'{{"{m.group(1)}":{m.group(2).strip()}}}'""",
            updated,
        )
        new_code = re.sub(
            r'''b"\{\s*'([^']+)'\s*:\s*([^}]+?)\s*\}"''',
            lambda m: f'''b"{{\'{m.group(1)}\':{m.group(2).strip()}}}"''',
            new_code,
        )
        # Also catch explicit double-quoted bytes in spaced JSON assertions like b'{"a": 1}'
        spaced_pattern = re.compile(r"""(b['"]\{[^'"]*?):\s+([^'"]*?\})(['"])""")
        new_code = spaced_pattern.sub(r"\1:\2\3", new_code)
        if new_code != updated:
            updated = new_code
            note = "Normalized compact JSON byte assertion for HTTPX 0.28 behavior change"

    # Pydantic V2 requires `class Config:` -> `model_config = ConfigDict(...)` or `@classmethod` on field_validator
    if pkg == "pydantic":
        if "from_attributes" not in updated and "orm_mode" in updated:
            updated = re.sub(
                r"class\s+Config:\s*\n\s+orm_mode\s*=\s*True",
                "model_config = ConfigDict(from_attributes=True)",
                updated,
            )
            if "ConfigDict" not in updated.splitlines()[0] and "from pydantic import" in updated:
                updated = re.sub(
                    r"(from pydantic import [^\n]+)",
                    lambda m: m.group(1) if "ConfigDict" in m.group(1) else m.group(1) + ", ConfigDict",
                    updated,
                    count=1,
                )
            note = "Migrated nested class Config(orm_mode=True) to model_config = ConfigDict(from_attributes=True)"
        elif "field_validator" in updated and "missing 1 required positional argument" in pytest_output:
            updated = re.sub(
                r"(@field_validator\([^\)]+\)\s*\n)(\s*)def\s+",
                r"\1\2@classmethod\n\2def ",
                updated,
            )
            note = "Added @classmethod to @field_validator for Pydantic V2 compatibility"

    # Catch stray pydantic V1 validator decorator still calling `cls` without `@classmethod`
    if pkg == "pydantic" and updated == code and "from pydantic import" in updated and "class Config:" in updated:
        candidate = re.sub(
            r"class\s+Config:\s*\n\s+orm_mode\s*=\s*True",
            "model_config = ConfigDict(from_attributes=True)",
            updated,
        )
        if candidate != updated:
            updated = candidate
            note = "Converted Config.orm_mode to ConfigDict(from_attributes=True)"

    if updated != code:
        try:
            ast.parse(updated)
            return updated, True, note
        except SyntaxError:
            return code, False, "Repair candidate failed AST validation"
    return code, False, ""


class MigrationWorkflow:
    """Orchestrates: Research -> Impact -> LibCST Codemod -> Validate -> Repair (<=3) -> HITL."""

    def __init__(
        self,
        config: DriftGuardConfig,
        retriever: VersionAwareHybridRetriever,
        tracer: OTelTracer,
        gateway: InferenceGateway | None = None,
    ) -> None:
        self.config = config
        self.retriever = retriever
        self.tracer = tracer
        self.gateway = gateway or InferenceGateway(config, tracer)

    def analyze_only(
        self,
        repo_path: Path,
        package: str,
        current_version: str,
        target_version: str,
        *,
        as_of_date: str | None = None,
        branch: str = "main",
        trace_id: str | None = None,
    ) -> tuple[ImpactReport, list, int]:
        tid = trace_id or new_id(24)
        with self.tracer.span(
            "driftguard.analyze_impact",
            trace_id=tid,
            attributes={"package": package, "from": current_version, "to": target_version},
        ) as sp:
            parsed = scan_repository(repo_path)
            findings = detect_breaking_changes(parsed, package)
            direct_files = sorted({f.file_path for f in findings})
            graph = build_dependency_graph(parsed)
            transitive, impacted_tests, g_nodes, g_edges = compute_blast_radius(graph, direct_files)
            usages = [
                u
                for pf in parsed
                for u in pf.usages
                if package.lower() in u.symbol.lower()
                or pf.file_path in direct_files
            ]
            repo_map = build_repo_map(parsed)

            # Seed VersionRAG with exact API symbols from breaking changes
            api_seeds = sorted({f.old_api.strip("()=.") for f in findings} | {package})
            query = f"Migrate {package} from {current_version} to {target_version} breaking changes {' '.join(api_seeds)}"
            evidence = self.retriever.retrieve(
                query,
                package=package,
                current_version=current_version,
                target_version=target_version,
                as_of_date=as_of_date,
                api_seeds=api_seeds,
                mode="version_aware_hybrid",
                branch=branch,
                top_k=5,
            )

            # Attach evidence URLs & chunk IDs to each finding
            ev_urls = [e.source_url for e in evidence if e.source_url]
            ev_ids = [e.chunk_id for e in evidence]
            for f in findings:
                f.evidence_urls = ev_urls[:3]
                f.evidence_chunk_ids = ev_ids[:3]

            # Count flagged docs via O(1) SQL COUNT(*) instead of deserializing every JSON row
            if hasattr(self.retriever.store, "count_flagged_docs"):
                flagged_docs = self.retriever.store.count_flagged_docs(  # type: ignore[attr-defined]
                    branch=branch, package=package, as_of_date=as_of_date
                )
            else:
                flagged_docs = sum(
                    1
                    for ch in self.retriever.store.list_chunks(
                        branch=branch, package=package, as_of_date=as_of_date
                    )
                    if ch.prompt_injection_flagged
                )

            impact = ImpactReport(
                files_analyzed=len(parsed),
                affected_files=direct_files,
                transitive_dependents=transitive,
                impacted_tests=impacted_tests,
                usages=usages[:120],
                findings=findings,
                repo_map=repo_map,
                graph_nodes=g_nodes,
                graph_edges=g_edges,
            )
            sp.attributes.update(
                {
                    "files_analyzed": len(parsed),
                    "affected_files": len(direct_files),
                    "findings": len(findings),
                    "evidence_count": len(evidence),
                }
            )
            return impact, evidence, flagged_docs

    def run(
        self,
        repo_path: Path,
        package: str,
        current_version: str,
        target_version: str,
        *,
        as_of_date: str | None = None,
        run_tests: bool = True,
        branch: str = "main",
    ) -> MigrationReport:
        t0 = time.perf_counter()
        run_id = new_id(12)
        trace_id = new_id(24)
        total_cost = 0.0
        cache_hits = 0
        redacted_total = 0
        unresolved: list[str] = []

        # Create an isolated writable branch for this agent run (BloodDB branching semantics)
        run_branch = f"run-{run_id}"
        try:
            self.retriever.store.create_branch(run_branch, from_branch=branch)
            active_branch = run_branch
        except Exception:
            active_branch = branch

        # 1. Research + Impact Analysis
        impact, evidence, flagged_docs = self.analyze_only(
            repo_path,
            package,
            current_version,
            target_version,
            as_of_date=as_of_date,
            branch=active_branch,
            trace_id=trace_id,
        )

        # Build shared prefix ONCE for all agent calls (SGLang RadixAttention / llama.blood)
        wrapped_docs = "\n\n".join(
            wrap_untrusted_doc(e.source_url, e.package, e.version, f"{e.title}\n{e.excerpt}")
            for e in evidence
        )
        shared_prefix, task_suffix, prefix_hash = self.gateway.build_prefix_ordered_prompt(
            system_rules="You are DriftGuard AI. Return evidence-grounded Python migration diffs only.",
            repo_map=impact.repo_map,
            untrusted_docs=wrapped_docs,
            task_suffix=f"Summarize migration plan for {package} {current_version} -> {target_version}.",
        )
        gw_plan = self.gateway.complete(
            trace_id=trace_id,
            shared_prefix=shared_prefix,
            task_suffix=task_suffix,
            prefix_hash=prefix_hash,
            deterministic_fallback=(
                f"Detected {len(impact.findings)} breaking changes across {len(impact.affected_files)} files."
            ),
        )
        total_cost += gw_plan.estimated_cost_usd
        cache_hits += int(gw_plan.prefix_cache_hit)
        redacted_total += gw_plan.redacted_secrets

        # Check evidence sufficiency
        if not evidence:
            unresolved.append("Insufficient versioned documentation evidence found; escalate to manual review.")

        # 2. Baseline tests (before migration)
        tests_before: TestRunResult | None = None
        if run_tests:
            with self.tracer.span("driftguard.pytest_before", trace_id=trace_id):
                tests_before = run_pytest_sandbox(repo_path, self.config)

        # 3. Deterministic LibCST Codemod Pass (upstream-first topological order per LLMigrate)
        patches: list[FilePatch] = []
        candidate_files: dict[str, str] = {}
        security_blocks: list[str] = []
        with self.tracer.span("driftguard.libcst_codemod", trace_id=trace_id):
            parsed = scan_repository(repo_path)
            dep_graph = build_dependency_graph(parsed)
            ordered_files = topological_migration_order(dep_graph, impact.affected_files)
            pf_by_path = {pf.file_path: pf for pf in parsed}
            for fpath in ordered_files:
                pf = pf_by_path.get(fpath)
                if pf is None:
                    continue
                new_code, rules, ast_ok = apply_codemod(pf.source, package)
                if new_code != pf.source:
                    patches.append(
                        FilePatch(
                            file_path=pf.file_path,
                            original_code=pf.source,
                            migrated_code=new_code,
                            unified_diff=make_unified_diff(pf.file_path, pf.source, new_code),
                            method="libcst_codemod",
                            ast_valid=ast_ok,
                            applied_rules=rules,
                        )
                    )
                    candidate_files[pf.file_path] = new_code
                else:
                    # Hybrid Tier-2 LLM fallback (invoked only when live LLM responds cleanly)
                    gw_patch = self.gateway.complete(
                        trace_id=trace_id,
                        shared_prefix=shared_prefix,
                        task_suffix=(
                            f"Migrate `{pf.file_path}` from {package} {current_version} to {target_version}. "
                            f"Return ONLY the complete updated Python file in a ```python block.\n\n{pf.source}"
                        ),
                        prefix_hash=prefix_hash,
                        deterministic_fallback="",
                        max_tokens=1500,
                    )
                    total_cost += gw_patch.estimated_cost_usd
                    cache_hits += int(gw_patch.prefix_cache_hit)
                    redacted_total += gw_patch.redacted_secrets
                    llm_code = _extract_python_code_block(gw_patch.content) if gw_patch.backend != "deterministic-local" else None
                    if llm_code and llm_code != pf.source:
                        patches.append(
                            FilePatch(
                                file_path=pf.file_path,
                                original_code=pf.source,
                                migrated_code=llm_code,
                                unified_diff=make_unified_diff(pf.file_path, pf.source, llm_code),
                                method="llm_patch",
                                ast_valid=True,
                                applied_rules=["LLM-HYBRID-FALLBACK"],
                            )
                        )
                        candidate_files[pf.file_path] = llm_code

        # 3.5 Pre-execution OWASP Security Gate (NEVER execute a patch introducing CWE sinks in pytest!)
        def _gate_patches(target_patches: list[FilePatch]) -> list[str]:
            blocked: list[str] = []
            for p in target_patches:
                cwe_hits = scan_patch_security(p.original_code, p.migrated_code)
                if cwe_hits:
                    for hit in cwe_hits:
                        msg = f"BLOCKED ({p.file_path}): {hit.rule_id} — {hit.detail}: {hit.line}"
                        if msg not in security_blocks:
                            security_blocks.append(msg)
                        if msg not in unresolved:
                            unresolved.append(msg)
                        blocked.append(p.file_path)
                for imp in detect_new_imports(p.original_code, p.migrated_code):
                    warn = (
                        f"Supply-chain check ({p.file_path}): patch introduces new external import '{imp}' "
                        "— verify against PyPI to prevent slopsquatting (OWASP LLM03)."
                    )
                    if warn not in unresolved:
                        unresolved.append(warn)
            return blocked

        for blocked_fp in _gate_patches(patches):
            candidate_files.pop(blocked_fp, None)

        # 4. Initial Validation + Bounded Review/Repair Loop (max 3 retries)
        tests_initial: TestRunResult | None = None
        tests_final: TestRunResult | None = None
        attempts = 1

        if run_tests and not security_blocks:
            with self.tracer.span("driftguard.pytest_initial", trace_id=trace_id):
                tests_initial = run_pytest_sandbox(repo_path, self.config, file_overrides=candidate_files)
            tests_final = tests_initial

            retry = 0
            while tests_final.exit_code != 0 and retry < self.config.max_repair_retries:
                retry += 1
                attempts += 1
                diag = f"{tests_final.stdout}\n{tests_final.stderr}"
                gw_rev = self.gateway.complete(
                    trace_id=trace_id,
                    shared_prefix=shared_prefix,
                    task_suffix=f"Repair attempt {retry}. Pytest failure:\n{diag[-1500:]}",
                    prefix_hash=prefix_hash,
                    deterministic_fallback="Applying targeted deterministic repair rule.",
                )
                total_cost += gw_rev.estimated_cost_usd
                cache_hits += int(gw_rev.prefix_cache_hit)
                redacted_total += gw_rev.redacted_secrets

                repaired_any = False
                for pf in parsed:
                    current_src = candidate_files.get(pf.file_path, pf.source)
                    new_src, changed, note = _apply_targeted_repair(pf.file_path, current_src, package, diag)
                    if changed:
                        cwe_hits = scan_patch_security(pf.source, new_src)
                        if cwe_hits:
                            for hit in cwe_hits:
                                msg = f"BLOCKED ({pf.file_path}): {hit.rule_id} — {hit.detail}: {hit.line}"
                                security_blocks.append(msg)
                                unresolved.append(msg)
                            continue
                        repaired_any = True
                        candidate_files[pf.file_path] = new_src
                        # Replace or append patch
                        existing = next((p for p in patches if p.file_path == pf.file_path), None)
                        if existing is not None:
                            existing.migrated_code = new_src
                            existing.unified_diff = make_unified_diff(
                                pf.file_path, existing.original_code, new_src
                            )
                            existing.method = "review_repair"
                            existing.applied_rules = sorted(set(existing.applied_rules + ["REVIEW-REPAIR"]))
                        else:
                            patches.append(
                                FilePatch(
                                    file_path=pf.file_path,
                                    original_code=pf.source,
                                    migrated_code=new_src,
                                    unified_diff=make_unified_diff(pf.file_path, pf.source, new_src),
                                    method="review_repair",
                                    ast_valid=True,
                                    applied_rules=["REVIEW-REPAIR"],
                                )
                            )
                        if note:
                            unresolved.append(f"Auto-repair note ({pf.file_path}): {note}")
                if security_blocks or not repaired_any:
                    if not security_blocks:
                        unresolved.append("No deterministic repair rule matched remaining test failure; escalate to human.")
                    break
                with self.tracer.span(f"driftguard.pytest_retry_{retry}", trace_id=trace_id):
                    tests_final = run_pytest_sandbox(repo_path, self.config, file_overrides=candidate_files)

        # Risk & final workflow state
        high_count = sum(1 for f in impact.findings if f.severity == "high")
        risk = "high" if (high_count > 0 or security_blocks) else ("medium" if impact.findings else "low")
        if security_blocks:
            state = "manual_review"
            recommendation = "BLOCKED by post-patch CWE security gate — manual security review required"
        elif run_tests and tests_final is not None and tests_final.exit_code == 0 and evidence:
            state = "human_approval"
            recommendation = "Ready for human review & merge"
        elif not run_tests and patches and evidence:
            state = "human_approval"
            recommendation = "Patches generated (tests skipped) — ready for review"
        else:
            state = "manual_review"
            recommendation = "Escalated for manual review (check failing tests or missing evidence)"

        return MigrationReport(
            run_id=run_id,
            package=package.lower(),
            current_version=current_version,
            target_version=target_version,
            as_of_date=as_of_date,
            state=state,
            risk_level=risk,  # type: ignore[arg-type]
            recommendation=recommendation,
            evidence=evidence,
            impact=impact,
            patches=patches,
            tests_before=tests_before,
            tests_after_initial=tests_initial,
            tests_after_final=tests_final,
            attempts=attempts,
            unresolved_notes=unresolved,
            redacted_secret_count=redacted_total,
            injection_flagged_docs=flagged_docs,
            total_duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            estimated_cost_usd=round(total_cost, 6),
            prefix_cache_hits=cache_hits,
            trace_id=trace_id,
        )
