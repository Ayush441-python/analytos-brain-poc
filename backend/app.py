
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graph_store import GraphStore, MAIN, ConflictError  # noqa: E402
from policies.cedar_policy import PolicyEngine  # noqa: E402
from ingestion.ingest import ingest_file  # noqa: E402

STORE = GraphStore()
POLICY = PolicyEngine()
SEED_DIR = ROOT / "seed-data"
DASHBOARD_DIR = ROOT / "dashboard"

ROLES = ["content-agent", "gtm-agent", "admin"]
RESOURCE_TYPES = ["Product", "Feature", "Metric", "Persona", "ICPSegment", "EmailThread", "Person", "Decision"]


def json_response(handler, status, payload):
    body = json.dumps(payload, indent=2).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.end_headers()
    handler.wfile.write(body)


def pending_branches_summary():
    out = []
    for branch in STORE.list_branches():
        if branch == MAIN:
            continue
        diff = STORE.diff_against_main(branch)
        out.append({
            "branch": branch,
            "added_nodes": len(diff["added_nodes"]),
            "changed_nodes": len(diff["changed_nodes"]),
            "added_edges": len(diff["added_edges"]),
            "sample_added": [f"{n['type']}: {n['props'].get('name', n['id'])}" for n in diff["added_nodes"][:6]],
        })
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # keep stdout clean; flip on for debugging

    def _serve_static(self, path):
        if path == "/":
            path = "/index.html"
        file_path = DASHBOARD_DIR / path.lstrip("/")
        if not file_path.exists() or not file_path.is_file():
            self.send_response(404)
            self.end_headers()
            return
        content_type = "text/html"
        if path.endswith(".js"):
            content_type = "application/javascript"
        elif path.endswith(".css"):
            content_type = "text/css"
        body = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)

        if path == "/api/entities":
            entity_type = query.get("type", [None])[0]
            nodes = STORE.list_nodes(entity_type, branch=MAIN)
            return json_response(self, 200, {"count": len(nodes), "nodes": nodes})

        if path == "/api/search":
            q = query.get("q", [""])[0]
            results = STORE.search(q, branch=MAIN)
            return json_response(self, 200, {"query": q, "count": len(results), "results": results})

        if path == "/api/branches":
            return json_response(self, 200, {"pending_branches": pending_branches_summary()})

        if path.startswith("/api/branches/") and path.endswith("/diff"):
            branch = path.split("/")[3]
            try:
                diff = STORE.diff_against_main(branch)
            except KeyError as e:
                return json_response(self, 404, {"error": str(e)})
            return json_response(self, 200, {"branch": branch, "diff": diff})

        if path.startswith("/api/branches/") and path.endswith("/conflicts"):
            branch = path.split("/")[3]
            try:
                conflicts = STORE.detect_conflicts(branch)
            except KeyError as e:
                return json_response(self, 404, {"error": str(e)})
            return json_response(self, 200, {"branch": branch, "conflicts": conflicts})

        if path == "/api/commits":
            return json_response(self, 200, {"commits": STORE.recent_changes()})

        if path == "/api/access":
            matrix = {role: {
                "allowed": POLICY.allowed_types(role, "read", RESOURCE_TYPES),
                "denied": [t for t in RESOURCE_TYPES if t not in POLICY.allowed_types(role, "read", RESOURCE_TYPES)],
            } for role in ROLES}
            return json_response(self, 200, {"roles": matrix})

        if path == "/api/seed-files":
            files = sorted(p.name for p in SEED_DIR.glob("*.md"))
            return json_response(self, 200, {"files": files})

        return self._serve_static(path)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return json_response(self, 400, {"error": "invalid JSON body"})

        if path == "/api/ingest":
            filename = payload.get("filename")
            if not filename:
                return json_response(self, 400, {"error": "filename required"})
            filepath = SEED_DIR / filename
            if not filepath.exists():
                return json_response(self, 404, {"error": f"no such seed file: {filename}"})
            result = ingest_file(STORE, filepath, actor=payload.get("actor", "ingestion-pipeline"))
            return json_response(self, 200, result)

        if path.startswith("/api/branches/") and path.endswith("/approve"):
            branch = path.split("/")[3]
            actor = payload.get("actor", "unknown-reviewer")
            resolutions = payload.get("resolutions")  # {node_id: {field: "main"|"branch"|literal}}
            try:
                diff = STORE.merge_branch(branch, actor=actor, message=payload.get("message", ""),
                                           resolutions=resolutions)
            except ConflictError as e:
                # 409 Conflict: merge refused, reviewer must resolve and re-approve with `resolutions`
                return json_response(self, 409, {"error": str(e), "branch": branch, "conflicts": e.conflicts})
            except (KeyError, ValueError) as e:
                return json_response(self, 400, {"error": str(e)})
            return json_response(self, 200, {"status": "merged", "branch": branch, "actor": actor,
                                              "diff_summary": {
                                                  "added_nodes": len(diff["added_nodes"]),
                                                  "changed_nodes": len(diff["changed_nodes"]),
                                              }})

        if path.startswith("/api/branches/") and path.endswith("/reject"):
            branch = path.split("/")[3]
            actor = payload.get("actor", "unknown-reviewer")
            reason = payload.get("reason", "")
            try:
                STORE.discard_branch(branch, actor=actor, reason=reason)
            except ValueError as e:
                return json_response(self, 400, {"error": str(e)})
            return json_response(self, 200, {"status": "rejected", "branch": branch})

        return json_response(self, 404, {"error": "not found"})

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()


def run(port=8420):
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Analytos Brain dashboard + API running on http://localhost:{port}")
    server.serve_forever()


if __name__ == "__main__":
    run()
