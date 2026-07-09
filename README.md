# Analytos Brain — Governed Context Layer POC

A working proof-of-concept of the full loop:
**Ingest → Extract → HITL Review → Merge to main → Serve (Dashboard + MCP) → Agents produce real work.**

## Important: substitution for Omnigraph

This environment has no network access, so the real
[Omnigraph](https://github.com/ModernRelay/omnigraph) engine could not be cloned, run, or tested
here. `graph_store.py` implements the same *governance semantics* Omnigraph provides — branches,
diffable commits, merge-to-main, actor attribution — as a small, dependency-free, git-style JSON
store, so the entire loop below is real and runnable, not mocked.

**This is the one part of the spec that is knowingly not the literal named engine.** Everything
built on top (schema, mutations, branch/diff/merge, HITL, Cedar-style policy, MCP tool surface,
dashboard, both agents) follows Omnigraph's actual model closely enough that swapping
`graph_store.py` for the real Omnigraph client should be mechanical — every method here
(`create_branch`, `apply_mutations`, `diff_against_main`, `merge_branch`) maps 1:1 onto an
Omnigraph branch/mutation/merge call. If you have real Omnigraph + network access, that swap is
the first thing to do before treating this as production-ready.

Similarly:
- **LLM extraction**: the default extractor (`ingestion/extractor.py`) is deterministic/rule-based
  (regex over a fixed markdown convention), because there was no network access to call an LLM API
  in this environment. A documented `extract_with_llm()` hook is in place (OpenAI-compatible,
  reads `OPENAI_API_KEY`) for real deployments with messier source docs — see the docstring there
  for what's stubbed vs. real.
- **MCP**: this ships a thin custom wrapper (`mcp_server.py`) exposing the same tools a real MCP
  server would (`search`, `get_product`, `get_persona`, `get_metrics`, …), policy-gated per actor
  role, with a minimal stdio JSON-RPC loop. It is not wired to the official
  `@modernrelay/omnigraph-mcp` package (not installable offline here).
- **Cedar**: `policies/cedar_policy.py` reproduces Cedar's evaluation semantics (explicit `forbid`
  always beats `permit`, default deny) over a small JSON policy file, rather than the real Cedar
  engine/DSL (would need the Rust toolchain / `cedar` crate).
- **Backend**: `backend/app.py` is Python stdlib only (`http.server`), not FastAPI — this sandbox
  has no `pip install` network access. Swapping to FastAPI is a mechanical change; the route table
  and handler bodies are already structured that way.

## Quickstart

```bash
cd analytos-brain
python3 run_demo.py          # runs the full loop end-to-end and prints every step
python3 backend/app.py       # starts dashboard + API on http://localhost:8420
```

No `pip install` is required to run this POC as-is — everything uses the Python 3 standard
library. (`OPENAI_API_KEY` + `pip install requests`-free `urllib` is only needed if you switch
`EXTRACTOR_BACKEND=llm`.)

## Architecture

```
seed-data/*.md
     │
     ▼
ingestion/parser.py  →  ingestion/extractor.py  →  graph_store.apply_mutations()
     │                                                       │
     │                                          writes to branch "ingest-<doc>"
     │                                                       │
     ▼                                                       ▼
dashboard "Review" tab  ◄────────── diff ────────── graph_store.diff_against_main()
     │
     │ approve → graph_store.merge_branch() → main   (actor attributed, audit-logged)
     │ reject  → graph_store.discard_branch()
     ▼
main branch (single source of truth)
     │
     ├── dashboard (Entities / Search / Recent Changes / Access Control tabs)
     └── mcp_server.MCPToolServer(actor_role) — Cedar-gated reads only, never sees branches
              │
              ├── agents/content_agent.py  (actor_role="content-agent")
              └── agents/gtm_agent.py      (actor_role="gtm-agent")
```

## Schema

**Node types:** `Product, Feature, Metric, Persona, ICPSegment, EmailThread, Person, Decision`
**Edge types:** `HAS_FEATURE, PROVEN_BY, TARGETS, DISCUSSED_IN, DECIDED_BY, PARTICIPANT, MAPS_TO_PRODUCT`

Node ids are deterministic slugs of `(type, natural_key)` — e.g. `product:stockly`,
`persona:operations-manager`. This is what makes ingestion idempotent at the entity level:
mutations are always upserts keyed by this id, so re-extracting the same fact from two documents
(e.g. "Operations Manager" appears in both the Stockly product doc and the ICP doc) merges into
one node instead of duplicating it. Doc-level idempotency is a second, cheaper layer on top: the
SHA-256 of a file's raw content is registered on merge, and re-ingesting byte-identical content is
a no-op branch-less skip (see `run_demo.py` step 10 and `ingestion/ingest.py`).

Each node also carries `source_docs`, a list of `{"filename", "section", "line"}` provenance
entries — see **Provenance** below — and each branch keeps a frozen `.base.json` snapshot of main
at creation time, used for merge conflict detection — see **Merge conflict detection** below.

## Governance guarantees demonstrated

- **No agent write lands on main without approval.** `apply_mutations()` raises if called with
  `branch="main"`; the only path to main is `merge_branch()`, which is only reachable from the
  dashboard's Approve button / `/api/branches/<name>/approve`.
- **Commits are attributed.** Every ingest, merge, and reject is logged in `data/commits.json`
  with an `actor` field, visible in the dashboard's Recent Changes tab.
- **Cedar-gated MCP access.** `mcp_server.MCPToolServer` is instantiated per actor role and checks
  every read against `policies/policies.json`. `content-agent` and `gtm-agent` are both denied
  `EmailThread`, `Person`, and `Decision` — demonstrated live in `run_demo.py` step 7 and in
  `agents/content_agent.py`, which deliberately attempts the denied read and reports the denial
  rather than hiding it.

## Demo use cases

- **Content Agent** (`agents/content_agent.py`) — `write_blog_post("Stockly")` queries only
  main-branch `Product`/`Feature`/`Metric` nodes via MCP, drafts a blog post, and reports which
  facts were used (`facts_used`) so every claim traces back to a graph node. It cannot see
  `EmailThread` content (client names, internal notes) — Cedar blocks it.
- **GTM Agent** (`agents/gtm_agent.py`) — `build_prospecting_brief("Inspectly")` queries
  `ICPSegment`/`Persona`/`Metric` nodes and produces a brief: target profile, trigger signals,
  competitor displacement angle, persona to contact, and an opening angle grounded in a real
  metric from the graph. Example company names are illustrative only (clearly separated in code,
  not sourced from the graph — the seed data has no company nodes).

## Merge conflict detection

Two branches can independently change the same node's same field (e.g. two ingestion runs both
touching `Product:Stockly.overview`). Naive last-write-wins merging would let the second merge
silently erase the first reviewer's approved change. Instead, every branch also freezes a `.base`
snapshot of main at creation time, and `GraphStore.merge_branch()` refuses to merge if:

- main's current value for a field differs from that branch's base snapshot (something else
  changed it after this branch was cut), **and**
- this branch's value for that field also differs from the base snapshot (this branch changed it
  too), **and**
- the two resulting values actually disagree.

On conflict, `merge_branch()` raises `ConflictError` (surfaced by the API as `409` with the
conflicting fields); the dashboard's Review tab renders a per-field "keep main" / "take branch"
choice and re-submits the merge with `resolutions` once the reviewer picks. See
`GraphStore.detect_conflicts()` and the module docstring in `graph_store.py` for the exact rule,
and `run_demo.py`-adjacent tests for a reproduction of the failure mode this prevents.

## Provenance

Every extracted fact carries `{"filename", "section", "line"}` — e.g. the `Inventory Forecasting`
feature node records that it came from `stockly-product-overview.md`, section `Features`, line 9.
This is populated by `ingestion/parser.py` (which tracks line numbers per bullet/section) and
threaded through `ingestion/extractor.py` into every mutation's `provenance` field. It's visible in
the dashboard's Entity Browser under each card's "source:" line. This is deliberately line-level,
not sentence-embedding or confidence-scored — enough to let a reviewer jump to the exact source
line without the complexity (or cost) of a real extraction-confidence pipeline.

## Known limitations / what's next

- Extraction is regex-based against a fixed markdown convention (see the 5 seed docs) — it will
  not generalize to arbitrary unstructured documents without the LLM backend.
- Merge conflict detection covers concurrent *edits* to the same field; it does not detect
  concurrent *deletions*, since there is no deletion path yet at all (see below).
- Deletions are not propagated: if a fact is removed from a source document, the corresponding
  node/edge is never removed from the graph. The pipeline is insert/upsert-only.
- Doc-level idempotency is coarse (whole-file content hash) — a one-character change anywhere in a
  file reprocesses the whole document. This is a performance cost, not a correctness bug: entity
  IDs stay stable either way, so re-processing never duplicates nodes, it just does unnecessary
  upsert work for unrelated facts in the same file.
- Search is substring/field-weighted, not true BM25 + vector + graph hybrid retrieval.
- No auth on the dashboard/API (matches spec: "Auth/SSO... basic auth or a shared token is fine" —
  neither is wired up here; add a shared-token check in `backend/app.py` before hosting this
  anywhere reachable).
- Explicitly out of scope for this POC (per the brief's own "out of scope" section) and not
  implemented: production hardening, scale testing, entity clustering/deduplication of
  near-duplicate names (e.g. "Analytos" vs "Analytos Inc."), relationship/extraction confidence
  scores, and hot-reloadable policies.

## File map

```
graph_store.py            git-style branch/commit/merge graph engine
mcp_server.py              Cedar-gated MCP-style tool server
run_demo.py                 end-to-end scripted walkthrough
ingestion/
  parser.py                 markdown -> structured sections
  extractor.py               structured sections -> typed graph mutations (rule-based + LLM hook)
  ingest.py                  orchestrates parse -> extract -> branch -> mutate, with idempotency
policies/
  policies.json              Cedar-style role policies
  cedar_policy.py             policy evaluation engine
agents/
  content_agent.py            Use case A
  gtm_agent.py                 Use case B
backend/
  app.py                      stdlib HTTP API + dashboard server
dashboard/
  index.html                   entity browser / search / review / changes / access control SPA
seed-data/*.md                the 5 provided seed documents
```
