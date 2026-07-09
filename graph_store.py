
import json
import os
import re
import hashlib
import time
import uuid
from pathlib import Path

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
BRANCHES_DIR = DATA_DIR / "branches"
COMMITS_FILE = DATA_DIR / "commits.json"
DOCS_FILE = DATA_DIR / "ingested_docs.json"

MAIN = "main"


class ConflictError(Exception):
    def __init__(self, branch, conflicts):
        self.branch = branch
        self.conflicts = conflicts
        fields = ", ".join(f"{c['node_id']}.{c['field']}" for c in conflicts)
        super().__init__(f"merge conflict on branch '{branch}': {fields}")


def slugify(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return re.sub(r"-+", "-", text).strip("-")


def node_id(node_type: str, natural_key: str) -> str:
    return f"{slugify(node_type)}:{slugify(natural_key)}"


def _empty_graph():
    return {"nodes": {}, "edges": []}


def _read_json(path, default):
    if not path.exists():
        return default
    with open(path) as f:
        return json.load(f)


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(path) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


class GraphStore:
    def __init__(self, data_dir: Path = DATA_DIR):
        self.data_dir = data_dir
        self.branches_dir = data_dir / "branches"
        self.commits_file = data_dir / "commits.json"
        self.docs_file = data_dir / "ingested_docs.json"
        self.branches_dir.mkdir(parents=True, exist_ok=True)
        if not self._branch_path(MAIN).exists():
            _write_json(self._branch_path(MAIN), _empty_graph())

    # ---------- low-level branch IO ----------

    def _branch_path(self, branch: str) -> Path:
        return self.branches_dir / f"{slugify(branch)}.json"

    def _base_path(self, branch: str) -> Path:
        return self.branches_dir / f"{slugify(branch)}.base.json"

    def branch_exists(self, branch: str) -> bool:
        return self._branch_path(branch).exists()

    def list_branches(self):
        return sorted(p.stem for p in self.branches_dir.glob("*.json") if not p.name.endswith(".base.json"))

    def read_branch(self, branch: str) -> dict:
        if not self.branch_exists(branch):
            raise KeyError(f"branch '{branch}' does not exist")
        return _read_json(self._branch_path(branch), _empty_graph())

    def _write_branch(self, branch: str, graph: dict):
        _write_json(self._branch_path(branch), graph)

    # ---------- branch lifecycle ----------

    def create_branch(self, branch: str, from_branch: str = MAIN) -> str:
        """Create a new branch as a snapshot of `from_branch`. Never writes to main directly."""
        if branch == MAIN:
            raise ValueError("cannot create a branch named 'main'")
        if self.branch_exists(branch):
            raise ValueError(f"branch '{branch}' already exists")
        base = self.read_branch(from_branch)
        base_copy = json.loads(json.dumps(base))
        self._write_branch(branch, json.loads(json.dumps(base)))  # deep copy: working state
        _write_json(self._base_path(branch), base_copy)           # deep copy: frozen base for conflict detection
        return branch

    def discard_branch(self, branch: str, actor: str, reason: str = ""):
        if branch == MAIN:
            raise ValueError("refusing to discard main")
        self._branch_path(branch).unlink(missing_ok=True)
        self._base_path(branch).unlink(missing_ok=True)
        self._log_commit(branch="(discarded)", actor=actor, action="reject",
                          message=f"Rejected branch '{branch}': {reason}", diff=None)

    # ---------- mutations (apply to a branch, never to main directly) ----------

    def apply_mutations(self, branch: str, mutations: list, actor: str, message: str) -> dict:
    
        if branch == MAIN:
            raise ValueError("direct mutation of main is forbidden; use merge_branch()")
        graph = self.read_branch(branch)
        before = json.loads(json.dumps(graph))

        for m in mutations:
            if m["op"] == "upsert_node":
                nid = node_id(m["type"], m["natural_key"])
                prov = m.get("provenance")
                if prov is None and m.get("source_doc"):
                    prov = {"filename": m["source_doc"], "section": None, "line": None}
                existing = graph["nodes"].get(nid)
                if existing:
                    existing["props"].update(m.get("props", {}))
                    if prov and prov not in existing.get("source_docs", []):
                        existing.setdefault("source_docs", []).append(prov)
                else:
                    graph["nodes"][nid] = {
                        "id": nid,
                        "type": m["type"],
                        "props": m.get("props", {}),
                        "source_docs": [prov] if prov else [],
                    }
            elif m["op"] == "upsert_edge":
                fid = node_id(m["from_type"], m["from_key"])
                tid = node_id(m["to_type"], m["to_key"])
                edge = {"from": fid, "to": tid, "type": m["edge_type"]}
                if edge not in graph["edges"]:
                    graph["edges"].append(edge)
            else:
                raise ValueError(f"unknown mutation op: {m['op']}")

        self._write_branch(branch, graph)
        diff = compute_diff(before, graph)
        self._log_commit(branch=branch, actor=actor, action="ingest", message=message, diff=diff)
        return diff

    # ---------- diff / merge / reject ----------

    def diff_against_main(self, branch: str) -> dict:
        return compute_diff(self.read_branch(MAIN), self.read_branch(branch))

    def detect_conflicts(self, branch: str) -> list:
        base_path = self._base_path(branch)
        base_graph = _read_json(base_path, _empty_graph()) if base_path.exists() else _empty_graph()
        branch_graph = self.read_branch(branch)
        main_graph = self.read_branch(MAIN)

        conflicts = []
        for nid, branch_node in branch_graph["nodes"].items():
            main_node = main_graph["nodes"].get(nid)
            if main_node is None:
                continue  # nothing in main yet to conflict with
            base_node = base_graph["nodes"].get(nid)
            base_props = base_node["props"] if base_node else {}

            branch_changed = branch_node["props"] != base_props
            main_changed = main_node["props"] != base_props
            if not (branch_changed and main_changed):
                continue

            all_fields = set(branch_node["props"]) | set(main_node["props"])
            for field in sorted(all_fields):
                bval = branch_node["props"].get(field)
                mval = main_node["props"].get(field)
                base_val = base_props.get(field)
                if bval == mval:
                    continue  # both sides ended up agreeing -- not a conflict
                if bval == base_val or mval == base_val:
                    continue  # only one side actually changed this specific field
                conflicts.append({
                    "node_id": nid,
                    "node_name": branch_node["props"].get("name", nid),
                    "field": field,
                    "base_value": base_val,
                    "main_value": mval,
                    "branch_value": bval,
                })
        return conflicts

    def merge_branch(self, branch: str, actor: str, message: str = "", resolutions: dict = None) -> dict:
       
        if branch == MAIN:
            raise ValueError("cannot merge main into itself")
        conflicts = self.detect_conflicts(branch)
        resolutions = resolutions or {}
        unresolved = [
            c for c in conflicts
            if c["field"] not in resolutions.get(c["node_id"], {})
        ]
        if unresolved:
            raise ConflictError(branch, unresolved)

        branch_graph = self.read_branch(branch)
        main_graph = self.read_branch(MAIN)
        diff = compute_diff(main_graph, branch_graph)

        for nid, node in branch_graph["nodes"].items():
            node_resolutions = resolutions.get(nid, {})
            if nid in main_graph["nodes"]:
                merged_props = dict(main_graph["nodes"][nid]["props"])
                merged_props.update(node["props"])  # branch wins non-conflicting fields
                for field, choice in node_resolutions.items():
                    if choice == "main":
                        merged_props[field] = main_graph["nodes"][nid]["props"].get(field)
                    elif choice == "branch":
                        merged_props[field] = node["props"].get(field)
                    else:
                        merged_props[field] = choice  # literal override value
                main_graph["nodes"][nid]["props"] = merged_props
                for sd in node.get("source_docs", []):
                    if sd not in main_graph["nodes"][nid]["source_docs"]:
                        main_graph["nodes"][nid]["source_docs"].append(sd)
            else:
                main_graph["nodes"][nid] = json.loads(json.dumps(node))
        for edge in branch_graph["edges"]:
            if edge not in main_graph["edges"]:
                main_graph["edges"].append(edge)

        self._write_branch(MAIN, main_graph)
        self._branch_path(branch).unlink(missing_ok=True)
        self._base_path(branch).unlink(missing_ok=True)
        merge_message = message or f"Merged '{branch}' into main"
        if conflicts:
            merge_message += f" (resolved {len(conflicts)} conflicting field(s))"
        self._log_commit(branch=MAIN, actor=actor, action="merge",
                          message=merge_message, diff=diff,
                          source_branch=branch)
        return diff

    # ---------- audit log ----------

    def _log_commit(self, branch, actor, action, message, diff, source_branch=None):
        commits = _read_json(self.commits_file, [])
        commits.append({
            "id": uuid.uuid4().hex[:10],
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "branch": branch,
            "source_branch": source_branch,
            "actor": actor,
            "action": action,  # ingest | merge | reject
            "message": message,
            "diff_summary": summarize_diff(diff) if diff else None,
        })
        _write_json(self.commits_file, commits)

    def recent_changes(self, limit=50):
        commits = _read_json(self.commits_file, [])
        return list(reversed(commits))[:limit]

    # ---------- doc-level idempotency registry ----------

    def doc_hash_seen(self, doc_hash: str) -> bool:
        registry = _read_json(self.docs_file, {})
        return doc_hash in registry

    def register_doc_hash(self, doc_hash: str, filename: str, branch: str):
        registry = _read_json(self.docs_file, {})
        registry[doc_hash] = {"filename": filename, "branch": branch,
                               "ingested_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        _write_json(self.docs_file, registry)

    # ---------- read layer ----------

    def get_node(self, nid: str, branch: str = MAIN):
        return self.read_branch(branch)["nodes"].get(nid)

    def list_nodes(self, node_type: str = None, branch: str = MAIN):
        graph = self.read_branch(branch)
        nodes = list(graph["nodes"].values())
        if node_type:
            nodes = [n for n in nodes if n["type"].lower() == node_type.lower()]
        return nodes

    def neighbors(self, nid: str, edge_type: str = None, branch: str = MAIN):
        graph = self.read_branch(branch)
        out = []
        for e in graph["edges"]:
            if e["from"] == nid and (edge_type is None or e["type"] == edge_type):
                out.append(graph["nodes"].get(e["to"]))
            elif e["to"] == nid and (edge_type is None or e["type"] == edge_type):
                out.append(graph["nodes"].get(e["from"]))
        return [n for n in out if n]

    def search(self, query: str, branch: str = MAIN, allowed_types=None):
        """Simple hybrid-ish search: substring match over name/props, scored by field hits.
        A stand-in for Omnigraph's BM25+vector+graph hybrid retrieval."""
        q = query.lower().strip()
        if not q:
            return []
        graph = self.read_branch(branch)
        results = []
        for n in graph["nodes"].values():
            if allowed_types is not None and n["type"] not in allowed_types:
                continue
            haystack = " ".join([n["type"], json.dumps(n["props"])]).lower()
            score = haystack.count(q)
            name = str(n["props"].get("name", ""))
            if q in name.lower():
                score += 5
            if score > 0:
                results.append((score, n))
        results.sort(key=lambda x: -x[0])
        return [n for _, n in results]


def compute_diff(before: dict, after: dict) -> dict:
    added_nodes, changed_nodes = [], []
    for nid, node in after["nodes"].items():
        if nid not in before["nodes"]:
            added_nodes.append(node)
        elif before["nodes"][nid]["props"] != node["props"]:
            changed_nodes.append({"id": nid, "before": before["nodes"][nid]["props"], "after": node["props"]})
    removed_nodes = [n for nid, n in before["nodes"].items() if nid not in after["nodes"]]

    before_edges = before["edges"]
    after_edges = after["edges"]
    added_edges = [e for e in after_edges if e not in before_edges]
    removed_edges = [e for e in before_edges if e not in after_edges]

    return {
        "added_nodes": added_nodes,
        "changed_nodes": changed_nodes,
        "removed_nodes": removed_nodes,
        "added_edges": added_edges,
        "removed_edges": removed_edges,
    }


def summarize_diff(diff: dict) -> dict:
    if not diff:
        return {}
    return {
        "added_nodes": len(diff.get("added_nodes", [])),
        "changed_nodes": len(diff.get("changed_nodes", [])),
        "removed_nodes": len(diff.get("removed_nodes", [])),
        "added_edges": len(diff.get("added_edges", [])),
        "removed_edges": len(diff.get("removed_edges", [])),
    }


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
