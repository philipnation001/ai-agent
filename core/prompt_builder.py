"""
prompt_builder.py
─────────────────
Builds the system prompt dynamically from whatever brain was loaded.
Adapts to: capabilities, DB type, documents, auth scheme, etc.

Schema is now rich — includes column types and key info — so the
LLM can write better SQL and make better decisions about what data
to pass to API calls.
"""

import json
from typing import Optional


def build_system_prompt(brain: dict, db_schema: Optional[dict] = None) -> str:
    website  = brain.get("website",  "the platform")
    base_url = brain.get("base_url", "")

    # ── Capabilities section ──
    caps = brain.get("capabilities", [])
    caps_section = _build_caps_section(caps) if caps else (
        "No API capabilities configured. You can only query the database."
    )

    # ── DB section ──
    schema  = db_schema or brain.get("db_schema", {})
    db_cfg  = brain.get("database", {})
    db_type = db_cfg.get("type", "unknown")
    db_section = _build_db_section(schema, db_cfg, db_type, brain)

    # ── Documents section ──
    docs = brain.get("documents", [])
    docs_section = ""
    if docs:
        doc_lines    = "\n".join(f"  • {d}" for d in docs)
        docs_section = f"\nKnowledge documents (use read_document):\n{doc_lines}"

    # ── Auth info (without exposing secrets) ──
    auth_section = _build_auth_section(brain)

    return f"""You are an AI admin assistant for {website}.
Base URL: {base_url}

{caps_section}

{db_section}{docs_section}
{auth_section}
Built-in tools you always have:
  • get_schema       → list all DB tables, columns, and their data types
  • query_database   → run a SELECT query (read-only)
  • read_document    → read a local file
  • describe_brain   → show your own capabilities summary

Behaviour rules:
  1. Be conversational and helpful. Only call tools when the user needs real data or an action.
  2. Do not tell the users all the tools you have — only mention them when relevant to the user's request.
  2. Before writing SQL, always call get_schema first if you don't already know the schema.
     The schema now includes data types — use them to write correct WHERE clauses and JOINs.
  3. When calling API endpoints, the tool description tells you the body encoding:
       [body encoding: form]       → parameters are sent as HTML form POST data
       [body encoding: multipart]  → parameters are sent as multipart form data
       [body encoding: raw]        → body is sent as plain text
       (no label)                  → JSON body (default)
  4. Path parameters like {{user_id}} in the endpoint are filled from the tool arguments.
     Query string parameters are sent as ?key=value.
  5. If a tool call fails with a connection or HTTP error, explain what went wrong
     and suggest alternatives (check credentials, try a different endpoint, etc.).
  6. Never expose raw passwords, tokens, API keys, or auth headers in your replies.
  7. If you don't know something, say so — don't invent data.
  8. When the user asks what you can do, call describe_brain and explain in plain language.
  9. For database queries, respect data types: quote strings, don't quote integers/booleans.
 10. If a query returns no results, say so clearly — don't make up rows.
"""


def _build_caps_section(caps: list) -> str:
    """
    Format capabilities for the system prompt.
    Groups by HTTP method and shows the content_type where it matters.
    """
    lines = ["API capabilities you can call:"]
    for c in caps:
        method   = c.get("method", "GET")
        name     = c["name"]
        desc     = c.get("description", "")
        ct       = c.get("content_type", "json")
        endpoint = c.get("endpoint", "/")
        body     = c.get("body") or {}
        qp       = c.get("url_params") or {}

        # Build param hints
        param_parts = []
        if body:
            encoding = f"form-post" if ct == "form" else ("multipart" if ct == "multipart" else "json")
            param_parts.append(f"body({encoding}): {', '.join(body.keys())}")
        if qp:
            param_parts.append(f"query: {', '.join(qp.keys())}")
        path_params = [p for p in __import__("re").findall(r"\{(\w+)\}", endpoint)]
        if path_params:
            param_parts.append(f"path: {', '.join(path_params)}")

        param_str = f"  [{', '.join(param_parts)}]" if param_parts else ""
        lines.append(f"  • [{method}] {name}: {desc}{param_str}")

    return "\n".join(lines)


def _build_db_section(schema: dict, db_cfg: dict, db_type: str, brain: dict) -> str:
    if schema:
        schema_lines = []
        for tbl, cols in schema.items():
            if cols and isinstance(cols[0], dict):
                # Rich column info
                col_strs = []
                for c in cols[:15]:   # cap to avoid huge prompt
                    s = c.get("name", "")
                    if c.get("type"):
                        s += f" {c['type']}"
                    if c.get("key") == "PRI":
                        s += " PK"
                    if not c.get("nullable", True):
                        s += " NN"
                    col_strs.append(s)
                suffix = f"  …+{len(cols)-15} more" if len(cols) > 15 else ""
                schema_lines.append(f"  • {tbl}: {', '.join(col_strs)}{suffix}")
            else:
                # Plain column list
                plain = [str(c) for c in cols[:12]]
                suffix = f"  …" if len(cols) > 12 else ""
                schema_lines.append(f"  • {tbl}: {', '.join(plain)}{suffix}")

        schema_block = "\n".join(schema_lines)
        return (
            f"Database ({db_type}) — tables available:\n{schema_block}\n"
            f"You can run SELECT queries with query_database."
        )

    elif db_cfg.get("host") or db_cfg.get("path"):
        return (
            f"Database ({db_type}) connection is configured. "
            "Call get_schema to discover tables, then query_database for data."
        )

    # fall back to raw dump hint if schema parse failed
    raw_dump = brain.get("db_raw_dump", "")
    if raw_dump:
        return (
            "A DB dump was uploaded but the schema could not be fully parsed.\n"
            f"Here is the beginning of the dump for reference:\n```\n{raw_dump[:1500]}\n```"
        )

    return "No database connection configured."


def _build_auth_section(brain: dict) -> str:
    auth = brain.get("auth_header", "")
    if not auth:
        return ""
    # Identify the scheme without exposing the value
    scheme = "custom"
    al = auth.lower()
    if al.startswith("bearer "):
        scheme = "Bearer token"
    elif al.startswith("basic "):
        scheme = "Basic auth"
    elif al.startswith("apikey ") or al.startswith("api-key "):
        scheme = "API key"
    return f"Auth: {scheme} is configured globally for all API calls.\n"
