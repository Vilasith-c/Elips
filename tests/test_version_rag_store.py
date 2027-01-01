from pathlib import Path

from driftguard.ingestion.corpus import build_seed_corpus
from driftguard.rag.retriever import VersionAwareHybridRetriever
from driftguard.rag.store import SQLiteBranchingStore


def test_branching_store_and_version_aware_rag(tmp_path: Path) -> None:
    store = SQLiteBranchingStore(tmp_path / "test.sqlite")
    store.put_chunks(build_seed_corpus(), branch="main")
    store.snapshot("snap-v1", branch="main")
    store.create_branch("agent-exp", from_branch="main")

    assert "agent-exp" in store.list_branches()
    assert store.list_snapshots()[0]["tag"] == "snap-v1"
    diff = store.diff_branches("main", "agent-exp")
    assert diff["only_in_left"] == [] and diff["only_in_right"] == []

    retriever = VersionAwareHybridRetriever(store, rrf_k=60)
    results = retriever.retrieve(
        "AsyncClient app=app TypeError unexpected keyword argument",
        package="httpx",
        current_version="0.27.0",
        target_version="0.28.0",
        as_of_date="2024-12-01T00:00:00Z",
        api_seeds=["AsyncClient", "app="],
        mode="version_aware_hybrid",
        top_k=3,
    )
    assert len(results) >= 1
    assert results[0].chunk_id == "httpx-0.28-app-removed"
    # Temporal cutoff excludes 2025 community canary doc
    assert all(r.chunk_id != "httpx-0.28-ipi-canary" for r in results)
    # Superseded 0.23.0 doc must NOT sneak into top results
    assert all(r.version != "0.23.0" for r in results)
    store.close()
