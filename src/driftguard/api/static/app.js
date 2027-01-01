"use strict";

function el(tag, attrs, children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "className") node.className = v;
      else if (k === "text") node.textContent = String(v);
      else node.setAttribute(k, String(v));
    }
  }
  if (Array.isArray(children)) {
    for (const child of children) {
      if (child === null || child === undefined) continue;
      if (typeof child === "string") node.appendChild(document.createTextNode(child));
      else node.appendChild(child);
    }
  }
  return node;
}

function clearAndAppend(containerId, node) {
  const c = document.getElementById(containerId);
  c.replaceChildren();
  if (node) c.appendChild(node);
}

function authHeaders() {
  const h = { "Content-Type": "application/json" };
  const tok = document.getElementById("apiToken")?.value.trim();
  if (tok) h["Authorization"] = `Bearer ${tok}`;
  return h;
}

function showTab(id, btn) {
  document.querySelectorAll("main > section").forEach((s) => s.classList.add("hidden"));
  document.getElementById(`tab-${id}`).classList.remove("hidden");
  document.querySelectorAll("button.tab").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  if (id === "traces") loadTraces();
}

function makeTable(headers, rows) {
  const thead = el("thead", null, [
    el("tr", null, headers.map((h) => el("th", { text: h }))),
  ]);
  const tbody = el(
    "tbody",
    null,
    rows.map((cells) => el("tr", null, cells.map((cell) => el("td", null, [cell]))))
  );
  return el("table", null, [thead, tbody]);
}

async function loadHealth() {
  try {
    const r = await fetch("/api/health", { headers: authHeaders() });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const d = await r.json();
    const wrap = el("div", { className: "row" });
    wrap.appendChild(
      el("span", {
        className: d.blood_stack.blood_browser_available ? "badge ok" : "badge",
        text: d.blood_stack.blood_browser_available ? "blood-browser ready" : "blood-browser off",
      })
    );
    wrap.appendChild(
      el("span", {
        className: d.blood_stack.blooddb.available ? "badge ok" : "badge",
        text: d.blood_stack.blooddb.available ? "BloodDB .bdb ready" : "BloodDB pending",
      })
    );
    wrap.appendChild(
      el("span", {
        className: d.blood_stack.llama_blood_online ? "badge ok" : "badge",
        text: d.blood_stack.llama_blood_online ? "llama.blood online" : "llama.blood standby",
      })
    );
    wrap.appendChild(el("span", { className: "badge", text: `${d.docs_indexed} versioned docs` }));
    wrap.appendChild(el("span", { className: "badge", text: `${d.branches} branches` }));
    clearAndAppend("statusBadges", wrap);
  } catch (err) {
    clearAndAppend("statusBadges", el("span", { className: "badge err", text: `Health error: ${err.message}` }));
  }
}

async function runMigration(fixture) {
  document.getElementById("migStatus").textContent = "Running AST + RepoGraph + VersionRAG + LibCST + sandbox pytest…";
  const r = await fetch("/api/migrate", {
    method: "POST",
    headers: authHeaders(),
    body: JSON.stringify({ fixture }),
  });
  const d = await r.json();
  if (!r.ok) {
    document.getElementById("migStatus").textContent = `Error: ${d.detail || r.status}`;
    return;
  }
  document.getElementById("migStatus").textContent = `Done in ${d.total_duration_ms} ms`;
  const tb = d.tests_before ? `${d.tests_before.passed}/${d.tests_before.total}` : "n/a";
  const ti = d.tests_after_initial ? `${d.tests_after_initial.passed}/${d.tests_after_initial.total}` : "n/a";
  const tf = d.tests_after_final ? `${d.tests_after_final.passed}/${d.tests_after_final.total}` : "n/a";

  const root = el("div");
  root.appendChild(
    el("div", { className: "grid" }, [
      el("div", { className: "card" }, [el("div", { className: "muted", text: "State" }), el("div", { className: "kpi", text: d.state })]),
      el("div", { className: "card" }, [el("div", { className: "muted", text: "Affected / Analyzed" }), el("div", { className: "kpi", text: `${d.impact.affected_files.length} / ${d.impact.files_analyzed}` })]),
      el("div", { className: "card" }, [el("div", { className: "muted", text: "Tests (Before → Init → Final)" }), el("div", { className: "kpi", text: `${tb} → ${ti} → ${tf}` })]),
      el("div", { className: "card" }, [el("div", { className: "muted", text: "Attempts / Prefix Cache Hits" }), el("div", { className: "kpi", text: `${d.attempts} / ${d.prefix_cache_hits}` })]),
    ])
  );

  const findingRows = d.impact.findings.map((f) => [
    f.rule_id,
    `${f.file_path}:${f.line}`,
    el("span", null, [el("code", { text: f.old_api }), " → ", el("code", { text: f.new_api })]),
    f.severity,
  ]);
  root.appendChild(
    el("div", { className: "card" }, [
      el("h3", { text: `Blast Radius & Breaking Changes (${d.impact.findings.length})` }),
      el("p", {
        className: "muted",
        text: `Direct: ${d.impact.affected_files.join(", ")} | Transitive: ${d.impact.transitive_dependents.join(", ")} | Impacted Tests: ${d.impact.impacted_tests.join(", ")}`,
      }),
      makeTable(["Rule", "File:Line", "Old → New", "Severity"], findingRows),
    ])
  );

  for (const p of d.patches) {
    root.appendChild(
      el("div", { className: "card" }, [
        el("h3", null, [
          `Patch: ${p.file_path} `,
          el("span", { className: "badge", text: p.method }),
          " ",
          el("span", { className: p.ast_valid ? "badge ok" : "badge err", text: `AST valid: ${p.ast_valid}` }),
        ]),
        el("pre", { className: "diff", text: p.unified_diff }),
      ])
    );
  }
  if (d.unresolved_notes?.length) {
    root.appendChild(
      el("div", { className: "card" }, [
        el("h3", { text: "Security & Repair Notes" }),
        el("ul", null, d.unresolved_notes.map((n) => el("li", { className: "muted", text: n }))),
      ])
    );
  }
  clearAndAppend("migOutput", root);
  loadHealth();
}

async function exportPR(fixture) {
  const r = await fetch("/api/export-pr", {
    method: "POST",
    headers: authHeaders(),
    body: JSON.stringify({ fixture }),
  });
  const d = await r.json();
  if (!r.ok) {
    document.getElementById("migStatus").textContent = `Export error: ${d.detail || r.status}`;
    return;
  }
  const card = el("div", { className: "card" }, [
    el("h3", { text: `PR Export Bundle (${fixture})` }),
    el("pre", { className: "diff", text: d.markdown }),
    el("pre", { className: "diff", text: d.patch }),
  ]);
  clearAndAppend("migOutput", card);
}

async function runSearch() {
  const params = new URLSearchParams({
    q: document.getElementById("ragQ").value,
    package: document.getElementById("ragPkg").value,
    target_version: document.getElementById("ragTgt").value,
    mode: document.getElementById("ragMode").value,
  });
  const r = await fetch(`/api/search?${params}`, { headers: authHeaders() });
  const d = await r.json();
  const rows = (d.results || []).map((x, i) => [
    String(i + 1),
    el("div", null, [el("strong", { text: x.title }), el("br"), el("span", { className: "muted", text: x.source_url })]),
    `${x.version} ${x.version_match ? "✓" : "⚠"}`,
    `${x.bm25_score} (#${x.bm25_rank})`,
    `${x.vector_score} (#${x.vector_rank})`,
    String(x.graph_boost),
    `${x.rrf_score} / ${x.rerank_score ?? "-"}`,
  ]);
  clearAndAppend(
    "ragOutput",
    el("div", { className: "card" }, [makeTable(["Rank", "Chunk", "Version", "BM25 (r)", "Vec (r)", "Graph", "RRF / Rerank"], rows)])
  );
}

async function runResolver() {
  const body = {
    requirements_text: document.getElementById("resInput").value,
    is_pyproject: document.getElementById("resFormat").value === "pyproject",
  };
  document.getElementById("resStatus").textContent = "Checking constraints via PyPI metadata…";
  const r = await fetch("/api/resolve", { method: "POST", headers: authHeaders(), body: JSON.stringify(body) });
  const d = await r.json();
  if (!r.ok) {
    document.getElementById("resStatus").textContent = `Error: ${d.detail || r.status}`;
    return;
  }
  document.getElementById("resStatus").textContent = d.compatible
    ? `Compatible (${d.checked_edges} edges checked)`
    : `${d.conflicts.length} conflict(s) found (${d.checked_edges} edges checked)`;
  const card = el("div", { className: "card" }, [
    el("h3", { text: d.compatible ? "No Conflicts Detected" : "Dependency Conflicts" }),
    d.conflicts.length
      ? makeTable(
          ["Requester", "Dependency", "Required", "Pinned", "Suggested Fix"],
          d.conflicts.map((c) => [`${c.requester}==${c.requester_version}`, c.dependency, c.required_spec, c.pinned_version, c.suggested_fix])
        )
      : el("p", { className: "muted", text: "All checked constraints are mutually satisfied." }),
  ]);
  clearAndAppend("resOutput", card);
}

async function runApiDiff() {
  const body = {
    old_source: document.getElementById("diffOld").value,
    new_source: document.getElementById("diffNew").value,
  };
  const r = await fetch("/api/api-diff", { method: "POST", headers: authHeaders(), body: JSON.stringify(body) });
  const d = await r.json();
  if (!r.ok) {
    clearAndAppend("diffOutput", el("div", { className: "card", text: `Error: ${d.detail || r.status}` }));
    return;
  }
  const rows = d.breaking_changes.map((x) => [x.symbol, x.change, x.severity, x.detail]);
  clearAndAppend(
    "diffOutput",
    el("div", { className: "card" }, [
      el("h3", { text: `Detected ${d.count} Breaking API Change(s)` }),
      rows.length ? makeTable(["Symbol", "Change", "Severity", "Detail"], rows) : el("p", { className: "muted", text: "No breaking signature changes detected." }),
    ])
  );
}

async function runBench() {
  document.getElementById("benchStatus").textContent = "Running ablation matrix + Time Machine fixtures…";
  const r = await fetch("/api/bench", { headers: authHeaders() });
  const d = await r.json();
  document.getElementById("benchStatus").textContent = `CI Eval Gate: ${d.ci_eval_gate_passed ? "PASSED" : "FAILED"}`;
  const wrap = el("div");
  wrap.appendChild(
    el("div", { className: "card" }, [
      el("h3", { text: "Retrieval Ablation Matrix" }),
      makeTable(
        ["Mode", "Recall@5", "Precision@5", "MRR", "NDCG@10", "Stale Ver Rate", "P95 ms"],
        d.retrieval_ablations.map((a) => [a.mode, a.recall_at_5, a.precision_at_5, a.mrr, a.ndcg_at_10, a.stale_version_rate, a.p95_latency_ms].map(String))
      ),
    ])
  );
  wrap.appendChild(
    el("div", { className: "card" }, [
      el("h3", { text: "Migration Time Machine (E2E)" }),
      makeTable(
        ["Case", "State", "File Recall", "Tests (Before → Init → Final)", "Attempts", "Duration ms"],
        d.time_machine_e2e.map((t) => [t.case, t.state, String(t.affected_file_recall), `${t.tests_before} → ${t.tests_after_initial} → ${t.tests_after_final}`, String(t.attempts), String(t.duration_ms)])
      ),
    ])
  );
  clearAndAppend("benchOutput", wrap);
}

async function loadTraces() {
  const r = await fetch("/api/traces?limit=40", { headers: authHeaders() });
  const d = await r.json();
  const rows = (d.spans || []).map((s) => [
    el("code", { text: s.name }),
    String(s.duration_ms),
    s.status,
    el("span", { className: "muted", text: JSON.stringify(s.attributes) }),
  ]);
  clearAndAppend("traceOutput", el("div", { className: "card" }, [makeTable(["Span", "Duration ms", "Status", "Attributes"], rows)]));
}

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("button.tab[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => showTab(btn.dataset.tab, btn));
  });
  document.getElementById("btnMigHttpx").addEventListener("click", () => runMigration("httpx"));
  document.getElementById("btnMigPyd").addEventListener("click", () => runMigration("pydantic"));
  document.getElementById("btnExportHttpx").addEventListener("click", () => exportPR("httpx"));
  document.getElementById("btnSearch").addEventListener("click", runSearch);
  document.getElementById("btnResolve").addEventListener("click", runResolver);
  document.getElementById("btnDiff").addEventListener("click", runApiDiff);
  document.getElementById("btnBench").addEventListener("click", runBench);
  document.getElementById("btnTraces").addEventListener("click", loadTraces);
  loadHealth();
});
