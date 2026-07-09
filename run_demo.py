import sys
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from graph_store import GraphStore, MAIN  # noqa: E402
from ingestion.ingest import ingest_directory  # noqa: E402
from mcp_server import MCPToolServer, PolicyDeniedError  # noqa: E402
from agents.content_agent import write_blog_post  # noqa: E402
from agents.gtm_agent import build_prospecting_brief  # noqa: E402


def line(title):
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def main():
    store = GraphStore()

    line("STEP 1-4: INGEST all seed docs (each writes to its own branch, never main)")
    results = ingest_directory(store, ROOT / "seed-data")
    for r in results:
        status = r["status"]
        if status == "branched":
            print(f"[{status}] {r['filename']} -> branch '{r['branch']}'  "
                  f"(+{r['diff_summary']['added_nodes']} nodes, +{r['diff_summary']['added_edges']} edges)")
        else:
            print(f"[{status}] {r['filename']} -- {r['reason']}")

    line("STEP 5: HITL REVIEW -- show a diff before approving")
    first_branch = results[0]["branch"]
    diff = store.diff_against_main(first_branch)
    print(f"Diff for branch '{first_branch}':")
    for n in diff["added_nodes"][:5]:
        print(f"  + {n['type']}: {n['props'].get('name', n['id'])}")

    line("STEP 5b: APPROVE all pending branches (merge to main, actor attributed)")
    for branch in list(store.list_branches()):
        if branch == MAIN:
            continue
        store.merge_branch(branch, actor="reviewer@analytos.ai", message="approved via demo script")
        print(f"merged '{branch}' into main (actor=reviewer@analytos.ai)")

    line("STEP 6: DASHBOARD read layer -- entity counts on main")
    graph = store.read_branch(MAIN)
    from collections import Counter
    for t, c in Counter(n["type"] for n in graph["nodes"].values()).items():
        print(f"  {t}: {c}")

    line("STEP 7: MCP + CEDAR -- content-agent is blocked from EmailThread")
    mcp = MCPToolServer(actor_role="content-agent")
    try:
        mcp.list_entities("EmailThread")
        print("BUG: EmailThread access was NOT blocked")
    except PolicyDeniedError as e:
        print(f"Correctly blocked: {e}")

    line("STEP 8: CONTENT AGENT -- 'write a blog post about Stockly'")
    blog = write_blog_post("Stockly")
    print(blog["blog_post_markdown"])
    print(f"\n[{len(blog['facts_used'])} traceable facts used -- "
          f"meets 3-fact requirement: {blog['meets_min_3_facts_requirement']}]")

    line("STEP 9: GTM AGENT -- 'who should we prospect for Inspectly'")
    brief = build_prospecting_brief("Inspectly")
    print(json.dumps(brief, indent=2))

    line("STEP 10: IDEMPOTENCY CHECK -- re-ingest an already-merged doc")
    from ingestion.ingest import ingest_file
    result = ingest_file(store, ROOT / "seed-data" / "stockly-product-overview.md")
    print(result)

    line("DEMO COMPLETE")
    print("Start the dashboard with:  python3 backend/app.py   then open http://localhost:8420")


if __name__ == "__main__":
    main()
