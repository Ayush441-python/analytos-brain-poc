
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp_server import MCPToolServer  # noqa: E402

# Plausible example companies per segment archetype, used only to illustrate
# the brief -- not sourced from the graph (the graph has no company nodes
# in this POC's seed data; a real deployment could hydrate this from a firmographic
# data provider queried by the agent as a separate, clearly-labeled step).
EXAMPLE_COMPANIES = {
    "mid-market retail": ["Harbor & Vine Home Goods", "Cascade Outdoor Supply", "Lumen Grocery Co."],
    "regulated manufacturing": ["Ironclad Precision Devices", "Bluepeak Diagnostics", "Meridian Surgical Components"],
}


def build_prospecting_brief(product_name: str) -> dict:
    mcp = MCPToolServer(actor_role="gtm-agent")

    product = mcp.get_product(product_name)
    if not product:
        return {"error": f"No approved knowledge found for product '{product_name}'."}

    segments = mcp.get_icp_segments(product_name)
    metrics = mcp.get_metrics(product_name)

    if not segments:
        return {"error": f"No ICP segments linked to '{product_name}' in approved graph knowledge."}

    briefs = []
    for seg in segments:
        seg_name = seg["props"]["name"]
        archetype = _match_archetype(seg_name)
        persona_name = _find_target_persona(mcp, seg)
        top_metric = metrics[0]["props"] if metrics else None
        opening_angle = (
            f"You're likely still relying on {seg['props'].get('trigger_signals', 'manual processes')}. "
            f"{product_name} customers like yours have seen "
            f"{top_metric['name'].lower()} of {top_metric['value']}."
            if top_metric else
            f"You're likely still relying on {seg['props'].get('trigger_signals', 'manual processes')}."
        )
        briefs.append({
            "segment": seg_name,
            "target_company_profile": seg["props"].get("firmographics", ""),
            "trigger_signals": seg["props"].get("trigger_signals", ""),
            "competitor_displacement_angle": seg["props"].get("competitor_displacement", ""),
            "persona_to_contact": persona_name,
            "example_companies": EXAMPLE_COMPANIES.get(archetype, ["(no example set for this segment)"]),
            "opening_angle": opening_angle,
        })

    return {"product": product_name, "briefs": briefs}


def _match_archetype(segment_name: str) -> str:
    name = segment_name.lower()
    if "retail" in name:
        return "mid-market retail"
    if "manufactur" in name:
        return "regulated manufacturing"
    return name


def _find_target_persona(mcp, segment_node):
    # graph stores the TARGETS edge; for simplicity in this POC we re-derive
    # it via the store directly since MCPToolServer doesn't expose raw edges.
    store = mcp.store
    from graph_store import MAIN
    graph = store.read_branch(MAIN)
    for e in graph["edges"]:
        if e["from"] == segment_node["id"] and e["type"] == "TARGETS":
            persona = store.get_node(e["to"], branch=MAIN)
            if persona and persona["type"] == "Persona":
                return persona["props"]["name"]
    return None


if __name__ == "__main__":
    product = sys.argv[1] if len(sys.argv) > 1 else "Stockly"
    result = build_prospecting_brief(product)
    import json
    print(json.dumps(result, indent=2))
