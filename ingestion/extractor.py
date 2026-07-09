
import os
import re
import json

EXTRACTOR_BACKEND = os.environ.get("EXTRACTOR_BACKEND", "rule")


def split_kv(text: str):
    """'Name: Description' -> ('Name', 'Description'); falls back to (text, '')."""
    if ":" in text:
        k, v = text.split(":", 1)
        return k.strip(), v.strip()
    return text.strip(), ""


def prov(filename: str, section: str, line: int):
    return {"filename": filename, "section": section, "line": line}


def extract_document(filename: str, doc: dict):
    """Dispatch on title prefix. Returns (doc_type, mutations, summary)."""
    if EXTRACTOR_BACKEND == "llm":
        return extract_with_llm(filename, doc)
    return _dispatch_rule_based(filename, doc)


def _dispatch_rule_based(filename, doc):
    title = doc["title"]
    if title.startswith("Product:"):
        return _extract_product(filename, doc)
    if title.startswith("ICP:"):
        return _extract_icp(filename, doc)
    if title.startswith("Email Thread:"):
        return _extract_email(filename, doc)
    raise ValueError(f"Unrecognized document type for '{filename}' (title: '{title}')")


def _extract_product(filename, doc):
    product_name = doc["title"].split("Product:", 1)[1].strip()
    sections = doc["sections"]
    mutations = []
    summary = []

    overview_section = sections.get("Overview", {"text": [], "start_line": None})
    overview_text = " ".join(t["text"] for t in overview_section["text"])
    overview_line = overview_section["text"][0]["line"] if overview_section["text"] else overview_section.get("start_line")
    mutations.append({
        "op": "upsert_node", "type": "Product", "natural_key": product_name,
        "props": {"name": product_name, "overview": overview_text},
        "provenance": prov(filename, "Overview", overview_line),
    })
    summary.append(f"Product '{product_name}'")

    for b in sections.get("Features", {}).get("bullets", []):
        fname, fdesc = split_kv(b["text"])
        mutations.append({
            "op": "upsert_node", "type": "Feature", "natural_key": f"{product_name}:{fname}",
            "props": {"name": fname, "description": fdesc, "product": product_name},
            "provenance": prov(filename, "Features", b["line"]),
        })
        mutations.append({
            "op": "upsert_edge", "from_type": "Product", "from_key": product_name,
            "to_type": "Feature", "to_key": f"{product_name}:{fname}", "edge_type": "HAS_FEATURE",
        })
        summary.append(f"Feature '{fname}' (line {b['line']})")

    for b in sections.get("Metrics", {}).get("bullets", []):
        mname, mvalue = split_kv(b["text"])
        mutations.append({
            "op": "upsert_node", "type": "Metric", "natural_key": f"{product_name}:{mname}",
            "props": {"name": mname, "value": mvalue, "product": product_name},
            "provenance": prov(filename, "Metrics", b["line"]),
        })
        mutations.append({
            "op": "upsert_edge", "from_type": "Product", "from_key": product_name,
            "to_type": "Metric", "to_key": f"{product_name}:{mname}", "edge_type": "PROVEN_BY",
        })
        summary.append(f"Metric '{mname}: {mvalue}' (line {b['line']})")

    for b in sections.get("Personas", {}).get("bullets", []):
        persona_name = b["text"]
        mutations.append({
            "op": "upsert_node", "type": "Persona", "natural_key": persona_name,
            "props": {"name": persona_name},
            "provenance": prov(filename, "Personas", b["line"]),
        })
        mutations.append({
            "op": "upsert_edge", "from_type": "Product", "from_key": product_name,
            "to_type": "Persona", "to_key": persona_name, "edge_type": "TARGETS",
        })
        summary.append(f"Persona '{persona_name}' (line {b['line']})")

    return "Product", mutations, summary


def _extract_icp(filename, doc):
    mutations = []
    summary = []
    for section_title, content in doc["sections"].items():
        if not section_title.startswith("Segment:"):
            continue
        segment_name = section_title.split("Segment:", 1)[1].strip()
        product_match = re.search(r"\(([^)]+)\)\s*$", segment_name)
        linked_product = product_match.group(1).strip() if product_match else None

        fields = {}
        field_lines = {}
        for b in content["bullets"]:
            k, v = split_kv(b["text"])
            fields[k] = v
            field_lines[k] = b["line"]

        props = {
            "name": segment_name,
            "firmographics": fields.get("Firmographics", ""),
            "trigger_signals": fields.get("Trigger Signals", ""),
            "competitor_displacement": fields.get("Competitor Displacement", ""),
        }
        mutations.append({
            "op": "upsert_node", "type": "ICPSegment", "natural_key": segment_name,
            "props": props,
            "provenance": prov(filename, section_title, content.get("start_line")),
        })
        summary.append(f"ICPSegment '{segment_name}'")

        target_persona = fields.get("Target Persona")
        if target_persona:
            mutations.append({
                "op": "upsert_node", "type": "Persona", "natural_key": target_persona,
                "props": {"name": target_persona},
                "provenance": prov(filename, section_title, field_lines.get("Target Persona")),
            })
            mutations.append({
                "op": "upsert_edge", "from_type": "ICPSegment", "from_key": segment_name,
                "to_type": "Persona", "to_key": target_persona, "edge_type": "TARGETS",
            })
            summary.append(f"Persona '{target_persona}'")

        if linked_product:
            mutations.append({
                "op": "upsert_edge", "from_type": "ICPSegment", "from_key": segment_name,
                "to_type": "Product", "to_key": linked_product, "edge_type": "MAPS_TO_PRODUCT",
            })

    return "ICP", mutations, summary


def _extract_email(filename, doc):
    title = doc["title"].split("Email Thread:", 1)[1].strip()
    fields = doc["header_fields"]  # key -> {"value","line"}
    mutations = []
    summary = []

    def fval(key, default=""):
        return fields.get(key, {}).get("value", default)

    def fline(key):
        return fields.get(key, {}).get("line")

    thread_key = filename  # filename guarantees uniqueness + stable re-ingest identity
    is_internal = "INTERNAL-ONLY" in title.upper()
    subject = fval("Subject", title)
    mutations.append({
        "op": "upsert_node", "type": "EmailThread", "natural_key": thread_key,
        "props": {
            "subject": subject,
            "from": fval("From"),
            "to": fval("To"),
            "product": fval("Product"),
            "internal_only": is_internal,
            "body_excerpt": doc["body"][:400],
        },
        "provenance": prov(filename, "header", fline("Subject") or 1),
    })
    summary.append(f"EmailThread '{subject}' (internal-only={is_internal})")

    product = fval("Product") or None
    if product:
        mutations.append({
            "op": "upsert_edge", "from_type": "EmailThread", "from_key": thread_key,
            "to_type": "Product", "to_key": product, "edge_type": "DISCUSSED_IN",
        })

    for field in ("From", "To"):
        email = fval(field) or None
        if email:
            mutations.append({
                "op": "upsert_node", "type": "Person", "natural_key": email,
                "props": {"email": email},
                "provenance": prov(filename, "header", fline(field)),
            })
            mutations.append({
                "op": "upsert_edge", "from_type": "Person", "from_key": email,
                "to_type": "EmailThread", "to_key": thread_key, "edge_type": "PARTICIPANT",
            })

    decision_text = fval("Decision") or None
    if decision_text:
        decision_key = f"decision:{filename}"
        mutations.append({
            "op": "upsert_node", "type": "Decision", "natural_key": decision_key,
            "props": {"summary": decision_text, "product": product or ""},
            "provenance": prov(filename, "body", fline("Decision")),
        })
        mutations.append({
            "op": "upsert_edge", "from_type": "Decision", "from_key": decision_key,
            "to_type": "EmailThread", "to_key": thread_key, "edge_type": "DECIDED_BY",
        })
        summary.append(f"Decision '{decision_text[:60]}...' (line {fline('Decision')})")

    return "EmailThread", mutations, summary


def extract_with_llm(filename: str, doc: dict):
    """Optional LLM extraction backend (OpenAI-compatible). Not used by default
    since it requires network + an API key; kept as the documented path to
    handle real, non-templated source documents. Falls back to the rule-based
    extractor if no key is configured, so the pipeline never silently no-ops.
    """
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return _dispatch_rule_based(filename, doc)

    import urllib.request
    prompt = f"""Extract structured entities from this document as JSON only, no prose.
Schema: {{"doc_type": "Product|ICP|EmailThread",
"products": [...], "features": [{{"name","description"}}],
"metrics": [{{"name","value"}}], "personas": [...],
"icp_segments": [...], "email": {{"subject","from","to","decision"}}}}

DOCUMENT ({filename}):
{doc.get('body','')}
"""
    body = json.dumps({
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
    }).encode()
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read())
    parsed = json.loads(payload["choices"][0]["message"]["content"])
    # NOTE: converting `parsed` into the same mutation list shape as the rule
    # based extractors (including per-field provenance/line info, which the
    # LLM would need to be prompted to return) is deployment-specific glue
    # left for the real environment where an API key + network are available.
    raise NotImplementedError(
        "LLM backend reaches the model successfully but the JSON->mutations "
        "mapping is left as an integration point for the target deployment; "
        "see _extract_product/_extract_icp/_extract_email for the mutation shapes to produce."
    )
