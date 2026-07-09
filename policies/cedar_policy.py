
import json
from pathlib import Path

POLICIES_FILE = Path(__file__).parent / "policies.json"


class PolicyEngine:
    def __init__(self, policies_file: Path = POLICIES_FILE):
        with open(policies_file) as f:
            self.policies = json.load(f)["policies"]

    def is_allowed(self, actor_role: str, action: str, resource_type: str) -> bool:
        matches = [
            p for p in self.policies
            if p["actor_role"] == actor_role
            and p["action"] == action
            and resource_type in p["resource_types"]
        ]
        if any(p["effect"] == "forbid" for p in matches):
            return False
        if any(p["effect"] == "permit" for p in matches):
            return True
        return False  # default deny

    def allowed_types(self, actor_role: str, action: str, candidate_types: list) -> list:
        return [t for t in candidate_types if self.is_allowed(actor_role, action, t)]

    def explain(self, actor_role: str, action: str, resource_type: str) -> str:
        allowed = self.is_allowed(actor_role, action, resource_type)
        verb = "permitted" if allowed else "denied"
        return f"actor_role='{actor_role}' action='{action}' resource_type='{resource_type}' -> {verb}"
