
import re
from pathlib import Path


def read_doc(path: Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def parse_markdown(text: str) -> dict:
    lines = text.splitlines()
    title = ""
    header_fields = {}  # key -> {"value": str, "line": int}
    sections = {}       # section_title -> {"start_line": int, "bullets": [{"text","line"}], "text": [{"text","line"}]}
    current_section = None

    for lineno, line in enumerate(lines, start=1):
        h1 = re.match(r"^#\s+(.*)", line)
        h2 = re.match(r"^##\s+(.*)", line)
        kv = re.match(r"^([A-Za-z][A-Za-z ]*):\s*(.+)$", line)
        bullet = re.match(r"^-\s+(.*)", line)

        if h1:
            title = h1.group(1).strip()
            current_section = None
            continue
        if h2:
            current_section = h2.group(1).strip()
            sections[current_section] = {"start_line": lineno, "bullets": [], "text": []}
            continue
        if current_section is None:
            # doc-level header fields (From:, To:, Subject:, Product:) or free body text
            if kv and not bullet:
                header_fields[kv.group(1).strip()] = {"value": kv.group(2).strip(), "line": lineno}
            elif line.strip():
                header_fields.setdefault("__body__", {"value": "", "line": lineno})
                header_fields["__body__"]["value"] = (
                    header_fields["__body__"]["value"] + " " + line.strip()
                ).strip()
            continue

        # inside a section
        if bullet:
            sections[current_section]["bullets"].append({"text": bullet.group(1).strip(), "line": lineno})
        elif kv:
            # e.g. "Decision: Approved ..." appearing as its own line within a section
            sections[current_section]["bullets"].append(
                {"text": f"{kv.group(1).strip()}: {kv.group(2).strip()}", "line": lineno}
            )
        elif line.strip():
            sections[current_section]["text"].append({"text": line.strip(), "line": lineno})

    body_field = header_fields.pop("__body__", {"value": "", "line": None})

    return {
        "title": title,
        "header_fields": header_fields,     # key -> {"value","line"}
        "sections": sections,               # section -> {"start_line","bullets":[{"text","line"}],"text":[{"text","line"}]}
        "body": body_field["value"],
    }
