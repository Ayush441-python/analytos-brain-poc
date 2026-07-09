
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from graph_store import GraphStore, MAIN  # noqa: E402
from policies.cedar_policy import PolicyEngine  # noqa: E402

READABLE_TYPES = ["Product", "Feature", "Metric", "Persona", "ICPSegment",
                   "EmailThread", "Person", "Decision"]


class PolicyDeniedError(Exception):
    pass


class MCPToolServer:
    """One instance per actor role, exactly like a deployed MCP server bound
    to one credential. All reads go through Cedar and only ever hit `main`
    (agents never see unmerged branches)."""

    def __init__(self, actor_role: str, store: GraphStore = None, policy: PolicyEngine = None):
        self.actor_role = actor_role
        self.store = store or GraphStore()
        self.policy = policy or PolicyEngine()

    def _check(self, resource_type: str):
        if not self.policy.is_allowed(self.actor_role, "read", resource_type):
            raise PolicyDeniedError(
                f"Cedar policy denied: actor_role='{self.actor_role}' "
                f"cannot read resource_type='{resource_type}'"
            )

    def _allowed_types(self):
        return self.policy.allowed_types(self.actor_role, "read", READABLE_TYPES)

    # ---- tools ----

    def search(self, query: str):
        allowed = self._allowed_types()
        return self.store.search(query, branch=MAIN, allowed_types=allowed)

    def get_product(self, name: str):
        self._check("Product")
        from graph_store import node_id
        return self.store.get_node(node_id("Product", name), branch=MAIN)

    def get_persona(self, name: str):
        self._check("Persona")
        from graph_store import node_id
        return self.store.get_node(node_id("Persona", name), branch=MAIN)

    def get_metrics(self, product_name: str):
        self._check("Metric")
        return [n for n in self.store.list_nodes("Metric", branch=MAIN)
                if n["props"].get("product") == product_name]

    def get_features(self, product_name: str):
        self._check("Feature")
        return [n for n in self.store.list_nodes("Feature", branch=MAIN)
                if n["props"].get("product") == product_name]

    def get_icp_segments(self, product_name: str = None):
        self._check("ICPSegment")
        segments = self.store.list_nodes("ICPSegment", branch=MAIN)
        if product_name:
            from graph_store import node_id
            pid = node_id("Product", product_name)
            graph = self.store.read_branch(MAIN)
            linked_ids = {e["from"] for e in graph["edges"]
                          if e["to"] == pid and e["type"] == "MAPS_TO_PRODUCT"}
            segments = [s for s in segments if s["id"] in linked_ids]
        return segments

    def list_entities(self, entity_type: str):
        self._check(entity_type)
        return self.store.list_nodes(entity_type, branch=MAIN)

    def tool_manifest(self):
        """What this actor is actually allowed to call -- useful for the
        dashboard's 'Access control' view and for demonstrating role scoping."""
        return {
            "actor_role": self.actor_role,
            "allowed_resource_types": self._allowed_types(),
            "denied_resource_types": [t for t in READABLE_TYPES if t not in self._allowed_types()],
        }


def serve_stdio(actor_role: str):
    """Minimal JSON-RPC-over-stdio loop: {"tool": "search", "args": {...}}
    per line -> {"result": ...} or {"error": ...}. A real MCP client (Claude
    Desktop/Code) speaks the full MCP JSON-RPC envelope; this is intentionally
    the minimum needed to demo policy-gated tool calls end to end."""
    server = MCPToolServer(actor_role)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            tool = getattr(server, req["tool"])
            result = tool(**req.get("args", {}))
            print(json.dumps({"result": result}))
        except PolicyDeniedError as e:
            print(json.dumps({"error": str(e), "error_type": "policy_denied"}))
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"error": str(e), "error_type": "tool_error"}))
        sys.stdout.flush()


if __name__ == "__main__":
    role = sys.argv[1] if len(sys.argv) > 1 else "content-agent"
    serve_stdio(role)
