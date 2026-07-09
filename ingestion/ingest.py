
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graph_store import GraphStore, hash_text  # noqa: E402
from ingestion.parser import read_doc, parse_markdown  # noqa: E402
from ingestion.extractor import extract_document  # noqa: E402


def ingest_file(store: GraphStore, filepath: Path, actor: str = "ingestion-pipeline", run_id: str = None):
    filepath = Path(filepath)
    filename = filepath.name
    raw = read_doc(filepath)
    doc_hash = hash_text(raw)

    if store.doc_hash_seen(doc_hash):
        return {
            "status": "skipped",
            "reason": "identical content already ingested (idempotent no-op)",
            "filename": filename,
        }

    doc = parse_markdown(raw)
    doc_type, mutations, summary = extract_document(filename, doc)

    run_id = run_id or f"ingest-{uuid.uuid4().hex[:6]}"
    branch = run_id
    if store.branch_exists(branch):
        branch = f"{run_id}-{int(time.time())}"
    store.create_branch(branch, from_branch="main")
    diff = store.apply_mutations(
        branch, mutations, actor=actor,
        message=f"Extracted {doc_type} facts from '{filename}'",
    )
    store.register_doc_hash(doc_hash, filename, branch)

    return {
        "status": "branched",
        "branch": branch,
        "doc_type": doc_type,
        "filename": filename,
        "entity_summary": summary,
        "diff_summary": {
            "added_nodes": len(diff["added_nodes"]),
            "changed_nodes": len(diff["changed_nodes"]),
            "added_edges": len(diff["added_edges"]),
        },
    }


def ingest_directory(store: GraphStore, seed_dir: Path, actor: str = "ingestion-pipeline"):
    results = []
    for filepath in sorted(Path(seed_dir).glob("*.md")):
        run_id = f"ingest-{filepath.stem}"
        results.append(ingest_file(store, filepath, actor=actor, run_id=run_id))
    return results


if __name__ == "__main__":
    seed_dir = Path(__file__).resolve().parents[1] / "seed-data"
    store = GraphStore()
    for r in ingest_directory(store, seed_dir):
        print(r)
