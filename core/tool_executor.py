"""
tool_executor.py
────────────────
Executes all tools the LLM can call:
  • Any API capability from brain["capabilities"]
  • get_schema         → live or offline schema
  • query_database     → SELECT via DBAdapter
  • read_document      → local file
  • describe_brain     → returns the agent's own capabilities summary

KEY IMPROVEMENT over original:
  The executor now reads capability["content_type"] to determine HOW
  to encode the request body:

    content_type = "json"       → requests.post(..., json=body)
    content_type = "form"       → requests.post(..., data=body)
    content_type = "multipart"  → requests.post(..., files=body)
    content_type = "raw"        → requests.post(..., data=raw_string, headers={Content-Type:text/plain})
    content_type = "none"       → no body at all (GET / DELETE)

  Extra per-capability headers (e.g. X-API-Key) are also merged in.
  Auth strategies (bearer / basic / api_key) are handled from brain config.
"""

import re
import json
import requests
from datetime import datetime
from pathlib import Path
from typing import Callable

from core.db_adapter import DBAdapter


# ─────────────────────────────────────────────
# LOGGER
# ─────────────────────────────────────────────
class ReasonLogger:
    def __init__(self, log_path: str = "logs/agent.reason.log"):
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        self.log_path = log_path

    def log(self, msg: str):
        ts   = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}"
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        print(line)


# ─────────────────────────────────────────────
# TOOL BUILDER
# ─────────────────────────────────────────────
def build_tools(brain: dict) -> list:
    """
    Convert brain capabilities into OpenAI-style tool definitions.
    Handles all content types and parameter locations correctly.
    """
    tools = []

    for cap in brain.get("capabilities", []):
        props    = {}
        required = []

        # ── path params (from URL template like /users/{user_id}) ──
        path_params = set(re.findall(r"\{(\w+)\}", cap.get("endpoint", "")))
        for p in path_params:
            if p not in props:
                props[p] = {
                    "type":        "string",
                    "description": f"URL path parameter: {p}"
                }
                required.append(p)

        # ── body params ──
        for param, ptype in (cap.get("body") or {}).items():
            if param not in props:   # don't overwrite path params
                props[param] = {
                    "type":        _json_type(ptype),
                    "description": f"{param} ({ptype})"
                }
                required.append(param)

        # ── url / query params ──
        for param, ptype in (cap.get("url_params") or {}).items():
            if param not in props:
                props[param] = {
                    "type":        _json_type(ptype),
                    "description": f"Query parameter: {param} ({ptype})"
                }
                # query params are usually optional — don't add to required
                # unless they were already in the body (mandatory)

        # build description with content type hint so the LLM knows
        ct     = cap.get("content_type", "json")
        method = cap.get("method", "GET")
        desc   = cap.get("description", cap["name"])
        if ct not in ("none", "json"):
            desc += f" [body encoding: {ct}]"

        tools.append({
            "type": "function",
            "function": {
                "name":        cap["name"],
                "description": desc,
                "parameters": {
                    "type":       "object",
                    "properties": props,
                    "required":   required
                }
            }
        })

    # ── built-in utility tools ──
    tools += [
        {
            "type": "function",
            "function": {
                "name": "get_schema",
                "description": (
                    "Return all database tables with their column names and data types. "
                    "Call this first before writing any SQL query."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []}
            }
        },
        {
            "type": "function",
            "function": {
                "name": "query_database",
                "description": (
                    "Run a read-only SELECT query on the connected database. "
                    "Only SELECT is allowed. Always call get_schema first to know the table structure."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "sql": {"type": "string", "description": "SQL SELECT statement"}
                    },
                    "required": ["sql"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "read_document",
                "description": "Read a local knowledge or documentation file by path.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "filepath": {"type": "string", "description": "Relative file path"}
                    },
                    "required": ["filepath"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "describe_brain",
                "description": (
                    "Return a summary of all available API capabilities "
                    "and the known database schema. Useful when the user asks "
                    "what you can do."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []}
            }
        }
    ]

    return tools


# ─────────────────────────────────────────────
# EXECUTOR
# ─────────────────────────────────────────────
class ToolExecutor:

    def __init__(self, brain: dict, db: DBAdapter, logger: ReasonLogger):
        self.brain      = brain
        self.db         = db
        self.logger     = logger
        self._cap_index = {c["name"]: c for c in brain.get("capabilities", [])}

    def execute(self, tool_name: str, tool_input: dict) -> str:
        self.logger.log(f"Tool call → '{tool_name}' args={json.dumps(tool_input)}")

        # ── API capability ──
        if tool_name in self._cap_index:
            return self._call_api(tool_name, tool_input)

        # ── built-ins ──
        dispatch = {
            "get_schema":     self._get_schema,
            "query_database": self._query_database,
            "read_document":  self._read_document,
            "describe_brain": self._describe_brain,
        }
        fn = dispatch.get(tool_name)
        if fn:
            return fn(tool_input)

        return json.dumps({"error": f"Unknown tool: {tool_name}"})

    # ─────────────────────────
    # API CALL  ← core fix
    # ─────────────────────────
    def _call_api(self, tool_name: str, args: dict) -> str:
        cap      = self._cap_index[tool_name]
        endpoint = cap["endpoint"]
        method   = cap.get("method", "GET").upper()
        ct       = cap.get("content_type", "json")   # json | form | multipart | raw | none

        # ── 1. Substitute {param} placeholders in the URL ──
        path_params = set(re.findall(r"\{(\w+)\}", endpoint))
        for key in path_params:
            endpoint = endpoint.replace(f"{{{key}}}", str(args.get(key, "")))

        url = self.brain["base_url"].rstrip("/") + endpoint

        # ── 2. Split args into query params vs body params ──
        url_param_keys = set((cap.get("url_params") or {}).keys())
        body_keys      = set((cap.get("body") or {}).keys())

        query_params = {k: v for k, v in args.items()
                        if k in url_param_keys and k not in path_params}

        # Body is everything that's not a path or query param
        body_args = {k: v for k, v in args.items()
                     if k not in path_params and k not in url_param_keys}

        # ── 3. Build headers ──
        headers = {}

        # Global auth
        auth_header = self.brain.get("auth_header", "")
        if auth_header:
            headers["Authorization"] = auth_header

        # Per-capability headers
        for hname, hval in (cap.get("headers") or {}).items():
            headers[hname] = hval

        # ── 4. Build the requests call kwargs based on content_type ──
        req_kwargs: dict = {
            "method":  method,
            "url":     url,
            "params":  query_params or None,
            "headers": headers,
            "timeout": 20,
        }

        if method == "GET" or ct == "none":
            # No body — query params only (already set above)
            pass

        elif ct == "json":
            if body_args:
                req_kwargs["json"] = body_args
                headers["Content-Type"] = "application/json"

        elif ct == "form":
            req_kwargs["data"] = body_args
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        elif ct == "multipart":
            # Build a files dict — all values as (filename, content, mime)
            # For plain text fields, pass as data instead
            files  = {}
            data   = {}
            for k, v in body_args.items():
                # If the value looks like a file path, treat as file upload
                if isinstance(v, str) and Path(v).exists():
                    files[k] = open(v, "rb")
                else:
                    data[k] = v
            if files:
                req_kwargs["files"] = files
                req_kwargs["data"]  = data
            else:
                # No actual files — fall back to form
                req_kwargs["data"] = body_args
                headers["Content-Type"] = "application/x-www-form-urlencoded"

        elif ct == "raw":
            raw_body = body_args.get("body") or json.dumps(body_args)
            req_kwargs["data"] = raw_body
            headers.setdefault("Content-Type", "text/plain")

        self.logger.log(
            f"  → {method} {url} ct={ct} params={query_params} body={body_args}"
        )

        try:
            resp = requests.request(**req_kwargs)
            # Try JSON first, fall back to raw text
            try:
                return json.dumps(resp.json(), indent=2)
            except Exception:
                return resp.text or f"HTTP {resp.status_code}"

        except requests.exceptions.Timeout:
            return json.dumps({"error": "Request timed out (20s)"})
        except requests.exceptions.ConnectionError as e:
            return json.dumps({"error": f"Connection failed: {e}"})
        except Exception as e:
            return json.dumps({"error": str(e)})

    # ─────────────────────────
    # SCHEMA
    # ─────────────────────────
    def _get_schema(self, _args: dict) -> str:
        schema = self.db.get_schema()
        if not schema:
            schema = self.brain.get("db_schema", {})

        # Return rich schema with types
        self.logger.log(f"  Schema: {list(schema.keys())}")

        # Format nicely for the LLM
        output = {}
        for table, cols in schema.items():
            if cols and isinstance(cols[0], dict):
                output[table] = [
                    f"{c['name']} {c.get('type','')}{'  [PK]' if c.get('key')=='PRI' else ''}{'  NOT NULL' if not c.get('nullable', True) else ''}"
                    for c in cols
                ]
            else:
                output[table] = cols   # plain list fallback

        return json.dumps(output, indent=2)

    # ─────────────────────────
    # QUERY
    # ─────────────────────────
    def _query_database(self, args: dict) -> str:
        sql = args.get("sql", "").strip()
        if not sql:
            return json.dumps({"error": "No SQL provided."})
        result = self.db.query(sql)
        self.logger.log(f"  SQL: {sql[:120]}")
        return result

    # ─────────────────────────
    # READ DOCUMENT
    # ─────────────────────────
    def _read_document(self, args: dict) -> str:
        filepath = args.get("filepath", "")
        path = Path(filepath)
        if not path.exists():
            alt = Path("uploads") / filepath
            if alt.exists():
                path = alt
            else:
                return json.dumps({"error": f"File not found: {filepath}"})
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
            self.logger.log(f"  Read '{path}' ({len(content)} chars)")
            return content[:8000]
        except Exception as e:
            return json.dumps({"error": str(e)})

    # ─────────────────────────
    # DESCRIBE BRAIN
    # ─────────────────────────
    def _describe_brain(self, _args: dict) -> str:
        caps = []
        for c in self.brain.get("capabilities", []):
            ct = c.get("content_type", "json")
            caps.append({
                "name":         c["name"],
                "description":  c.get("description", ""),
                "method":       c.get("method", "GET"),
                "endpoint":     c.get("endpoint", "/"),
                "body_encoding": ct,
                "params":        list((c.get("body") or {}).keys()),
                "query_params":  list((c.get("url_params") or {}).keys()),
            })

        schema = self.db.get_schema() or self.brain.get("db_schema", {})
        table_summary = {}
        for t, cols in schema.items():
            if cols and isinstance(cols[0], dict):
                table_summary[t] = [c["name"] for c in cols]
            else:
                table_summary[t] = cols

        return json.dumps({
            "website":      self.brain.get("website", ""),
            "base_url":     self.brain.get("base_url", ""),
            "capabilities": caps,
            "db_tables":    table_summary,
        }, indent=2)


# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────
def _json_type(ptype: str) -> str:
    ptype = str(ptype).lower()
    if "int" in ptype:
        return "integer"
    if any(t in ptype for t in ("float", "double", "decimal", "number")):
        return "number"
    if "bool" in ptype:
        return "boolean"
    return "string"
