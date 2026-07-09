
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp_server import MCPToolServer, PolicyDeniedError  # noqa: E402


def write_blog_post(topic: str) -> dict:
    mcp = MCPToolServer(actor_role="content-agent")

    product = mcp.get_product(topic)
    if not product:
        return {"error": f"No approved knowledge found for product '{topic}'."}

    features = mcp.get_features(topic)
    metrics = mcp.get_metrics(topic)

    # Prove the Cedar boundary is real, not assumed: attempt the denied read
    # and record what happened, rather than silently skipping it.
    email_access_attempt = None
    try:
        mcp.list_entities("EmailThread")
        email_access_attempt = "UNEXPECTED: EmailThread access was allowed"
    except PolicyDeniedError as e:
        email_access_attempt = f"blocked as expected: {e}"

    facts_used = []
    body_lines = [f"# {product['props']['name']}: {_headline(product, metrics)}", ""]
    body_lines.append(product["props"].get("overview", ""))
    body_lines.append("")

    if features:
        body_lines.append("## What it does")
        for f in features:
            body_lines.append(f"- **{f['props']['name']}** - {f['props']['description']}")
            facts_used.append(f"Feature: {f['props']['name']}")
        body_lines.append("")

    if metrics:
        body_lines.append("## Results customers see")
        for m in metrics[:5]:
            body_lines.append(f"- {m['props']['name']}: **{m['props']['value']}**")
            facts_used.append(f"Metric: {m['props']['name']} = {m['props']['value']}")
        body_lines.append("")

    body_lines.append(
        "*This draft was generated entirely from approved graph knowledge "
        "(main branch). No external sources or internal email content were used.*"
    )

    return {
        "topic": topic,
        "blog_post_markdown": "\n".join(body_lines),
        "facts_used": facts_used,
        "fact_count": len(facts_used),
        "meets_min_3_facts_requirement": len(facts_used) >= 3,
        "email_access_attempt": email_access_attempt,
    }


def _headline(product, metrics):
    if metrics:
        top = metrics[0]["props"]
        return f"how we hit {top['value']} {top['name'].lower()}"
    return "an overview"


if __name__ == "__main__":
    topic = sys.argv[1] if len(sys.argv) > 1 else "Stockly"
    result = write_blog_post(topic)
    print(result["blog_post_markdown"] if "blog_post_markdown" in result else result)
    print("\n---\nFacts used:", result.get("facts_used"))
    print("Email access attempt:", result.get("email_access_attempt"))
