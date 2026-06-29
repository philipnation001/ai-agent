"""
brain_analyzer.py
─────────────────
Takes whatever the user uploads (API JSON + DB file) and produces a
normalized brain.json that the rest of the system can use regardless of format.

SUPPORTED API INPUT FORMATS:
  • Our own format      (capabilities[], database{}, base_url, etc.)
  • OpenAPI 3.x         (paths{}, components{}, servers[])
  • Swagger 2.x         (paths{}, host, basePath)
  • Postman v2.1        (item[]{name, request{}})
  • HAR format          (log.entries[])
  • Simple endpoint list (any array of {name,method,endpoint,...})
  • Unknown dict        (best-effort extraction)

SUPPORTED DB INPUT FORMATS:
  • MySQL / PostgreSQL SQL dump  (.sql)
  • SQLite database file         (.db / .sqlite / .sqlite3)
  • JSON schema description      (.json  with tables/columns structure)
  • Plain text schema            (.txt  — best-effort parse)
  • No DB file at all            (agent still works via API only)

ENDPOINT BODY TYPE DETECTION:
  Capabilities carry a `content_type` field so the executor knows
  exactly how to encode the request:
    "json"       → Content-Type: application/json           (default)
    "form"       → Content-Type: application/x-www-form-urlencoded
    "multipart"  → Content-Type: multipart/form-data
    "raw"        → Content-Type: text/plain  (body sent as-is)
    "none"       → no body (GET / DELETE with no body)
"""

import re
import json
import sqlite3
import os
from pathlib import Path
from typing import Optional


# ─────────────────────────────────────────────────────
# KNOWN CONTENT-TYPE → INTERNAL TOKEN MAPPING
# ─────────────────────────────────────────────────────
_CT_MAP = {
    "application/json":                  "json",
    "application/x-www-form-urlencoded": "form",
    "multipart/form-data":               "multipart",
    "text/plain":                        "raw",
    "text/xml":                          "raw",
    "application/xml":                   "raw",
    "application/octet-stream":          "raw",
}

def _normalise_ct(raw_ct: str) -> str:
    """Map a raw Content-Type header value OR our internal token to our canonical token."""
    if not raw_ct:
        return "json"
    raw_ct = raw_ct.lower().split(";")[0].strip()
    # Already one of our internal tokens
    if raw_ct in ("json", "form", "multipart", "raw", "none"):
        return raw_ct
    # Common shorthands
    if raw_ct in ("form-data", "formdata", "urlencoded", "form-urlencoded"):
        return "form"
    return _CT_MAP.get(raw_ct, "json")


# ─────────────────────────────────────────────────────
# 1.  API JSON NORMALISER
# ─────────────────────────────────────────────────────
def normalize_api_brain(raw: dict | list) -> dict:
    """
    Accept the user's brain/api-docs JSON in any reasonable shape and
    return a guaranteed-shape dict the rest of the system can rely on.

    Handles:
      A) Our own format        (capabilities[], database{}, base_url, etc.)
      B) OpenAPI 3.x           (paths{}, components{}, servers[])
      C) Swagger 2.x           (swagger: "2.0", host, basePath, paths{})
      D) Postman collection    (info{} + item[])
      E) HAR log               (log.entries[])
      F) Plain array of caps   ([{name, method, endpoint}, ...])
      G) Unknown dict          (best-effort field extraction)
    """

    # ── plain list of capabilities ──
    if isinstance(raw, list):
        return _fill_defaults({"capabilities": _normalise_cap_list(raw)})

    # ── already our own format ──
    if "capabilities" in raw:
        brain = dict(raw)
        brain["capabilities"] = _normalise_cap_list(brain["capabilities"])
        return _fill_defaults(brain)

    # ── OpenAPI 3.x ──
    if "openapi" in raw:
        return _from_openapi3(raw)

    # ── Swagger 2.x ──
    if raw.get("swagger", "").startswith("2"):
        return _from_swagger2(raw)

    # ── OpenAPI/Swagger with paths + info (no version key) ──
    if "paths" in raw and "info" in raw:
        if "host" in raw:
            return _from_swagger2(raw)
        return _from_openapi3(raw)

    # ── Postman collection v2.x ──
    if "info" in raw and "item" in raw:
        return _from_postman(raw)

    # ── HAR ──
    if "log" in raw and "entries" in raw.get("log", {}):
        return _from_har(raw)

    # ── Fallback: try to extract anything useful ──
    return _from_unknown(raw)


# ─────────────────────────────────────────────────────
# NORMALISE A SINGLE CAPABILITY
# ─────────────────────────────────────────────────────
def _normalise_cap(cap: dict) -> dict:
    """
    Accept any capability shape and return a guaranteed-shape dict.

    Unified output schema:
      name          str   - safe identifier
      description   str
      method        str   - GET | POST | PUT | PATCH | DELETE
      endpoint      str   - path with optional {param} placeholders
      content_type  str   - json | form | multipart | raw | none
      body          dict  - {param: type_str}   for body params
      url_params    dict  - {param: type_str}   for query-string params
      path_params   list  - [str]               auto-detected from endpoint
      headers       dict  - {Header-Name: value}  extra headers
      auth          str   - "bearer" | "basic" | "api_key" | "none"
    """
    method = cap.get("method", "GET").upper()

    # ── detect content_type from the capability spec ──
    # Support multiple spellings in input:
    #   content_type, contentType, content-type, "form-data" key, "body" key, etc.
    explicit_ct = (
        cap.get("content_type")
        or cap.get("contentType")
        or cap.get("content-type")
        or ""
    )
    ct = _normalise_ct(explicit_ct) if explicit_ct else None

    # If the capability has a "form-data" key → it's a form post
    form_data_body = cap.get("form-data") or cap.get("form_data") or {}
    json_body      = cap.get("body") or cap.get("json") or cap.get("json_body") or {}
    raw_body       = cap.get("raw") or cap.get("raw_body") or ""
    multipart_body = cap.get("multipart") or cap.get("files") or {}

    # Infer content_type when not explicit
    if ct is None:
        if form_data_body:
            ct = "form"
        elif multipart_body:
            ct = "multipart"
        elif raw_body:
            ct = "raw"
        elif json_body:
            ct = "json"
        elif method in ("GET", "DELETE") and not json_body:
            ct = "none"
        else:
            ct = "json"

    # Merge all body sources into one `body` dict (with their types)
    merged_body: dict = {}
    for src in (json_body, form_data_body, multipart_body):
        if isinstance(src, dict):
            for k, v in src.items():
                merged_body[k] = str(v) if not isinstance(v, str) else v
    if isinstance(raw_body, dict):
        merged_body.update({k: str(v) for k, v in raw_body.items()})

    # url / query params
    url_params = (
        cap.get("url_params")
        or cap.get("query_params")
        or cap.get("params")
        or cap.get("query")
        or {}
    )
    if not isinstance(url_params, dict):
        url_params = {}

    # path params – auto-detect from endpoint template
    endpoint   = cap.get("endpoint") or cap.get("path") or cap.get("url") or "/"
    path_params = re.findall(r"\{(\w+)\}", endpoint)

    # headers
    headers = cap.get("headers") or cap.get("header") or {}
    if not isinstance(headers, dict):
        headers = {}

    # auth hint
    auth = cap.get("auth") or cap.get("auth_type") or "none"

    return {
        "name":         _safe_name(cap.get("name") or cap.get("operationId") or "endpoint"),
        "description":  cap.get("description") or cap.get("summary") or cap.get("name") or "",
        "method":       method,
        "endpoint":     endpoint,
        "content_type": ct,
        "body":         merged_body,
        "url_params":   url_params,
        "path_params":  path_params,
        "headers":      headers,
        "auth":         auth,
    }


def _normalise_cap_list(caps: list) -> list:
    return [_normalise_cap(c) for c in caps if isinstance(c, dict)]


# ─────────────────────────────────────────────────────
# FILL DEFAULTS ON THE BRAIN DICT
# ─────────────────────────────────────────────────────
def _fill_defaults(brain: dict) -> dict:
    brain.setdefault("website",    "AI Agent")
    brain.setdefault("base_url",   "http://localhost")
    brain.setdefault("auth_header", "")
    brain.setdefault("capabilities", [])
    brain.setdefault("database",   {})
    brain.setdefault("documents",  [])
    return brain


# ─────────────────────────────────────────────────────
# FORMAT-SPECIFIC PARSERS
# ─────────────────────────────────────────────────────
def _from_openapi3(raw: dict) -> dict:
    caps     = []
    servers  = raw.get("servers", [{}])
    base_url = servers[0].get("url", "") if servers else ""
    website  = raw.get("info", {}).get("title", "API Agent")
    components_schemas = raw.get("components", {}).get("schemas", {})

    for path, methods in raw.get("paths", {}).items():
        # handle $ref at path level
        if "$ref" in methods:
            continue
        for method, spec in methods.items():
            if not isinstance(spec, dict):
                continue
            if method.upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
                continue

            body_props   = {}
            url_params   = {}
            ct_token     = "none" if method.upper() in ("GET", "DELETE") else "json"
            extra_headers = {}

            # parameters (path + query)
            for param in spec.get("parameters", []):
                # resolve $ref
                if "$ref" in param:
                    param = _resolve_ref(param["$ref"], components_schemas)
                if not param:
                    continue
                pname = param.get("name", "")
                pin   = param.get("in", "")
                ptype = param.get("schema", {}).get("type", "string")
                if pin in ("path", "query"):
                    url_params[pname] = ptype

            # request body
            rb = spec.get("requestBody", {})
            for ct_raw, cval in rb.get("content", {}).items():
                ct_token = _normalise_ct(ct_raw)
                schema   = cval.get("schema", {})
                # resolve $ref
                if "$ref" in schema:
                    schema = _resolve_ref(schema["$ref"], components_schemas)
                for pname, pval in (schema or {}).get("properties", {}).items():
                    body_props[pname] = pval.get("type", "string")

            # security → auth hint
            auth_schemes = spec.get("security", raw.get("security", []))
            auth_hint    = _detect_auth_hint(auth_schemes)

            cap_name = (
                spec.get("operationId")
                or f"{method}_{path.strip('/').replace('/', '_').replace('{','').replace('}','')}"
            )

            caps.append({
                "name":         _safe_name(cap_name),
                "description":  spec.get("summary") or spec.get("description") or cap_name,
                "method":       method.upper(),
                "endpoint":     path,
                "content_type": ct_token,
                "body":         body_props,
                "url_params":   url_params,
                "path_params":  re.findall(r"\{(\w+)\}", path),
                "headers":      extra_headers,
                "auth":         auth_hint,
            })

    return _fill_defaults({"website": website, "base_url": base_url, "capabilities": caps})


def _from_swagger2(raw: dict) -> dict:
    """Parse Swagger 2.0 (petstore-style)."""
    caps     = []
    proto    = (raw.get("schemes") or ["http"])[0]
    host     = raw.get("host", "localhost")
    base     = raw.get("basePath", "/")
    base_url = f"{proto}://{host}{base}"
    website  = raw.get("info", {}).get("title", "API Agent")
    definitions = raw.get("definitions", {})

    for path, methods in raw.get("paths", {}).items():
        for method, spec in methods.items():
            if not isinstance(spec, dict):
                continue
            if method.upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                continue

            body_props  = {}
            url_params  = {}
            ct_token    = "none" if method.upper() == "GET" else "json"

            consumes = spec.get("consumes") or raw.get("consumes") or ["application/json"]
            if consumes:
                ct_token = _normalise_ct(consumes[0])

            for param in spec.get("parameters", []):
                if "$ref" in param:
                    param = _resolve_ref(param["$ref"], definitions)
                if not param:
                    continue
                pin   = param.get("in", "")
                pname = param.get("name", "")
                ptype = param.get("type", "string")
                if pin in ("query", "path"):
                    url_params[pname] = ptype
                elif pin == "body":
                    schema = param.get("schema", {})
                    if "$ref" in schema:
                        schema = _resolve_ref(schema["$ref"], definitions)
                    for k, v in (schema or {}).get("properties", {}).items():
                        body_props[k] = v.get("type", "string")
                elif pin == "formData":
                    ct_token = "form"
                    body_props[pname] = ptype

            cap_name = (
                spec.get("operationId")
                or f"{method}_{path.strip('/').replace('/','_')}"
            )

            caps.append({
                "name":         _safe_name(cap_name),
                "description":  spec.get("summary") or spec.get("description") or cap_name,
                "method":       method.upper(),
                "endpoint":     path,
                "content_type": ct_token,
                "body":         body_props,
                "url_params":   url_params,
                "path_params":  re.findall(r"\{(\w+)\}", path),
                "headers":      {},
                "auth":         "none",
            })

    return _fill_defaults({"website": website, "base_url": base_url, "capabilities": caps})


def _from_postman(raw: dict) -> dict:
    caps     = []
    base_url = ""
    website  = raw.get("info", {}).get("name", "API Agent")

    def _walk(items):
        nonlocal base_url
        for item in items:
            if "item" in item:          # folder → recurse
                _walk(item["item"])
                continue
            req = item.get("request", {})
            if not req:
                continue

            url_obj = req.get("url", {})
            if isinstance(url_obj, str):
                full_url = url_obj
                parts    = full_url.split("/")
                path     = "/" + "/".join(parts[3:]) if len(parts) > 3 else "/"
            else:
                raw_parts = url_obj.get("path", [])
                path = "/" + "/".join(
                    f"{{{p[1:-1]}}}" if isinstance(p, str) and p.startswith(":") else str(p)
                    for p in raw_parts
                )
                proto = url_obj.get("protocol", "http")
                host  = ".".join(url_obj.get("host", []))
                if host and not base_url:
                    base_url = f"{proto}://{host}"

            method     = req.get("method", "GET").upper()
            body_props = {}
            ct_token   = "none" if method == "GET" else "json"
            headers    = {}

            # headers
            for h in req.get("header", []):
                if isinstance(h, dict):
                    hname = h.get("key", "")
                    hval  = h.get("value", "")
                    if hname.lower() == "content-type":
                        ct_token = _normalise_ct(hval)
                    else:
                        headers[hname] = hval

            # body
            body_raw = req.get("body", {})
            mode = body_raw.get("mode", "")
            if mode == "raw":
                ct_token = ct_token if ct_token != "none" else "json"
                try:
                    parsed = json.loads(body_raw.get("raw", "{}"))
                    body_props = {k: type(v).__name__ for k, v in parsed.items()}
                except Exception:
                    pass
            elif mode == "urlencoded":
                ct_token = "form"
                for entry in body_raw.get("urlencoded", []):
                    body_props[entry.get("key", "")] = "string"
            elif mode == "formdata":
                ct_token = "multipart"
                for entry in body_raw.get("formdata", []):
                    body_props[entry.get("key", "")] = entry.get("type", "string")

            # query params
            url_params = {}
            for q in (url_obj.get("query", []) if isinstance(url_obj, dict) else []):
                url_params[q.get("key", "")] = "string"

            caps.append({
                "name":         _safe_name(item.get("name", "endpoint")),
                "description":  item.get("name", ""),
                "method":       method,
                "endpoint":     path,
                "content_type": ct_token,
                "body":         body_props,
                "url_params":   url_params,
                "path_params":  re.findall(r"\{(\w+)\}", path),
                "headers":      headers,
                "auth":         "none",
            })

    _walk(raw.get("item", []))
    return _fill_defaults({"website": website, "base_url": base_url, "capabilities": caps})


def _from_har(raw: dict) -> dict:
    """Parse HTTP Archive (HAR) format."""
    caps    = []
    base_url = ""
    entries = raw.get("log", {}).get("entries", [])

    for entry in entries:
        req  = entry.get("request", {})
        url  = req.get("url", "")
        method = req.get("method", "GET").upper()

        # extract base_url from first entry
        if not base_url and url:
            from urllib.parse import urlparse
            p = urlparse(url)
            base_url = f"{p.scheme}://{p.netloc}"
            path = p.path or "/"
        else:
            from urllib.parse import urlparse
            path = urlparse(url).path or "/"

        ct_token   = "none" if method == "GET" else "json"
        body_props = {}
        url_params = {}

        # post data
        pd = req.get("postData", {})
        if pd:
            raw_ct = pd.get("mimeType", "")
            ct_token = _normalise_ct(raw_ct)
            for param in pd.get("params", []):
                body_props[param.get("name", "")] = "string"
            if pd.get("text") and not body_props:
                try:
                    parsed = json.loads(pd["text"])
                    if isinstance(parsed, dict):
                        body_props = {k: type(v).__name__ for k, v in parsed.items()}
                except Exception:
                    pass

        # query params
        for qp in req.get("queryString", []):
            url_params[qp.get("name", "")] = "string"

        caps.append({
            "name":         _safe_name(method + "_" + path.strip("/").replace("/", "_") or "root"),
            "description":  f"{method} {path}",
            "method":       method,
            "endpoint":     path,
            "content_type": ct_token,
            "body":         body_props,
            "url_params":   url_params,
            "path_params":  re.findall(r"\{(\w+)\}", path),
            "headers":      {},
            "auth":         "none",
        })

    return _fill_defaults({"base_url": base_url, "capabilities": caps})


def _from_unknown(raw: dict) -> dict:
    """Last-resort: treat top-level keys as endpoint names if they look like routes."""
    caps = []
    for key, val in raw.items():
        if isinstance(val, dict) and any(
            k in val for k in ("url", "endpoint", "method", "path")
        ):
            cap = dict(val)
            cap["name"] = _safe_name(key)
            caps.append(_normalise_cap(cap))
    return _fill_defaults({"capabilities": caps})


# ─────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────
def _safe_name(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", str(s).strip())[:64]


def _resolve_ref(ref: str, definitions: dict) -> dict:
    """Simple $ref resolver — only handles local #/... refs."""
    if not ref.startswith("#/"):
        return {}
    parts = ref.lstrip("#/").split("/")
    node  = definitions
    for p in parts[1:]:   # skip the first segment (definitions/components)
        if isinstance(node, dict):
            node = node.get(p, {})
        else:
            return {}
    return node if isinstance(node, dict) else {}


def _detect_auth_hint(security_list: list) -> str:
    for scheme in security_list or []:
        if isinstance(scheme, dict):
            keys = list(scheme.keys())
            for k in keys:
                kl = k.lower()
                if "bearer" in kl or "jwt" in kl:
                    return "bearer"
                if "basic" in kl:
                    return "basic"
                if "api" in kl or "key" in kl:
                    return "api_key"
    return "none"


# ─────────────────────────────────────────────────────
# 2.  DB FILE ANALYSER
# ─────────────────────────────────────────────────────
def analyze_db_file(filepath: str) -> dict:
    """
    Returns:
      {
        "type":     "mysql" | "postgresql" | "sqlite" | "unknown",
        "schema":   {
            "table_name": [
                {"name": "col", "type": "VARCHAR(255)", "nullable": True, "key": "PRI"}
            ]
        },
        "raw_dump": "..."   (first 4000 chars for SQL dumps)
      }

    Schema columns are now FULL objects (not just names) so the agent
    can write smarter queries.
    """
    path = Path(filepath)
    ext  = path.suffix.lower()

    if not path.exists():
        return {"type": "unknown", "schema": {}, "raw_dump": ""}

    # ── SQLite binary ──
    if ext in (".db", ".sqlite", ".sqlite3") or _is_sqlite(filepath):
        return _parse_sqlite(filepath)

    # ── SQL text dump ──
    if ext == ".sql":
        return _parse_sql_dump(filepath)

    # ── JSON schema ──
    if ext == ".json":
        return _parse_json_schema(filepath)

    # ── plain text schema ──
    if ext in (".txt", ".md"):
        return _parse_text_schema(filepath)

    # ── try SQL dump anyway (peek at first bytes) ──
    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(512)
        if any(kw in head.upper() for kw in ("CREATE TABLE", "INSERT INTO", "DROP TABLE")):
            return _parse_sql_dump(filepath)
    except Exception:
        pass

    return {"type": "unknown", "schema": {}, "raw_dump": ""}


def _col_list(schema_dict: dict) -> dict:
    """
    Return a simplified view {table: [col_name, ...]} from the full schema.
    Used for backward-compat with code that expects plain lists.
    """
    return {t: [c["name"] if isinstance(c, dict) else c for c in cols]
            for t, cols in schema_dict.items()}


def _is_sqlite(filepath: str) -> bool:
    try:
        with open(filepath, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except Exception:
        return False


def _parse_sqlite(filepath: str) -> dict:
    schema = {}
    try:
        conn = sqlite3.connect(filepath)
        cur  = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [row[0] for row in cur.fetchall()]
        for t in tables:
            cur.execute(f"PRAGMA table_info(`{t}`)")
            schema[t] = [
                {
                    "name":     row[1],
                    "type":     row[2],
                    "nullable": not row[3],
                    "key":      "PRI" if row[5] else ""
                }
                for row in cur.fetchall()
            ]
        conn.close()
    except Exception as e:
        schema["_error"] = [{"name": str(e), "type": "", "nullable": True, "key": ""}]
    return {"type": "sqlite", "schema": schema, "raw_dump": ""}


def _parse_sql_dump(filepath: str) -> dict:
    """
    Works for both MySQL and PostgreSQL dumps.
    Extracts table → column details via CREATE TABLE parsing.
    Now captures: column name, data type, nullability, key constraints.
    """
    schema  = {}
    db_type = "mysql"

    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except Exception as e:
        return {"type": "unknown", "schema": {}, "raw_dump": f"Read error: {e}"}

    # detect PostgreSQL
    if "PostgreSQL" in content[:300] or "pg_dump" in content[:300]:
        db_type = "postgresql"

    # ── parse CREATE TABLE blocks ──
    table_pattern = re.compile(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?(\w+)[`\"\]]?\s*\((.*?)\);",
        re.IGNORECASE | re.DOTALL
    )

    for match in table_pattern.finditer(content):
        table_name = match.group(1)
        body       = match.group(2)

        cols = []
        for line in body.splitlines():
            line = line.strip().rstrip(",")
            # skip table-level constraints
            if re.match(r"(PRIMARY\s+KEY|UNIQUE\s+KEY|KEY|INDEX|CONSTRAINT|CHECK|FOREIGN)", line, re.I):
                continue
            # grab column name (first token) + type (second token)
            col_match = re.match(
                r"[`\"\[]?(\w+)[`\"\]]?\s+([A-Za-z]+(?:\([^)]*\))?)",
                line
            )
            if col_match:
                cname  = col_match.group(1)
                ctype  = col_match.group(2).upper()
                # key detection
                is_pk  = bool(re.search(r"PRIMARY\s+KEY", line, re.I))
                is_uni = bool(re.search(r"\bUNIQUE\b",    line, re.I))
                is_nn  = bool(re.search(r"NOT\s+NULL",    line, re.I))
                cols.append({
                    "name":     cname,
                    "type":     ctype,
                    "nullable": not is_nn,
                    "key":      "PRI" if is_pk else ("UNI" if is_uni else ""),
                })

        if cols:
            schema[table_name] = cols

    return {"type": db_type, "schema": schema, "raw_dump": content[:4000]}


def _parse_json_schema(filepath: str) -> dict:
    """
    Handles several JSON schema formats:
      { tables: { name: [cols] } }             ← our own format
      { name: { columns: [...] } }             ← SQLAlchemy-style
      [ { name:"t", columns:[{name:"c"}] } ]   ← array format
      { table: ["col1", "col2"] }              ← simple column list
    """
    schema = {}
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        return {"type": "unknown", "schema": {}, "raw_dump": str(e)}

    def _to_col_obj(c) -> dict:
        if isinstance(c, str):
            return {"name": c, "type": "", "nullable": True, "key": ""}
        if isinstance(c, dict):
            return {
                "name":     c.get("name") or c.get("field") or c.get("column") or "",
                "type":     c.get("type") or c.get("data_type") or "",
                "nullable": c.get("nullable", True),
                "key":      c.get("key") or ("PRI" if c.get("primary_key") else ""),
            }
        return {"name": str(c), "type": "", "nullable": True, "key": ""}

    # array of table objects
    if isinstance(raw, list):
        for item in raw:
            tname = item.get("name") or item.get("table")
            cols  = item.get("columns") or item.get("fields") or []
            if tname:
                schema[tname] = [_to_col_obj(c) for c in cols]

    # { tables: {name: [cols]} }
    elif isinstance(raw, dict) and "tables" in raw:
        for tname, tcols in raw["tables"].items():
            if isinstance(tcols, list):
                schema[tname] = [_to_col_obj(c) for c in tcols]
            elif isinstance(tcols, dict):
                schema[tname] = [{"name": k, "type": "", "nullable": True, "key": ""}
                                  for k in tcols.keys()]

    # { table_name: [col1, col2] }
    elif isinstance(raw, dict) and all(isinstance(v, list) for v in raw.values()):
        for tname, cols in raw.items():
            schema[tname] = [_to_col_obj(c) for c in cols]

    # { table_name: { columns: [...] } }
    elif isinstance(raw, dict):
        for tname, tval in raw.items():
            if isinstance(tval, dict):
                cols = tval.get("columns") or tval.get("fields") or list(tval.keys())
                schema[tname] = [_to_col_obj(c) for c in cols]

    return {"type": "mysql", "schema": schema, "raw_dump": ""}


def _parse_text_schema(filepath: str) -> dict:
    """
    Best-effort parser for plain-text schema descriptions.
    Looks for patterns like:
      users (id, name, email)
      Table: orders
        - id INT
        - user_id INT
    """
    schema = {}
    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except Exception:
        return {"type": "unknown", "schema": {}, "raw_dump": ""}

    def _mk(name, type_=""):
        return {"name": name, "type": type_.upper(), "nullable": True, "key": ""}

    # Pattern 1: tablename (col, col, col)
    for match in re.finditer(r"(\w+)\s*\(([^)]+)\)", content):
        tname = match.group(1)
        parts = [c.strip().split() for c in match.group(2).split(",") if c.strip()]
        cols  = [_mk(p[0], p[1] if len(p) > 1 else "") for p in parts]
        if len(cols) > 1:
            schema[tname] = cols

    # Pattern 2: "Table: tablename" followed by dash/bullet columns
    current = None
    for line in content.splitlines():
        m = re.match(r"[Tt]able[:\s]+(\w+)", line.strip())
        if m:
            current = m.group(1)
            schema.setdefault(current, [])
            continue
        if current:
            col = re.match(r"[-*•]\s*(\w+)(?:\s+(\w+))?", line.strip())
            if col:
                schema[current].append(_mk(col.group(1), col.group(2) or ""))

    return {"type": "mysql", "schema": schema, "raw_dump": content[:2000]}


# ─────────────────────────────────────────────────────
# 3.  MERGE INTO FINAL BRAIN
# ─────────────────────────────────────────────────────
def build_final_brain(api_path: str, db_path: Optional[str] = None,
                       db_credentials: Optional[dict] = None) -> dict:
    """
    Reads API JSON + optional DB file, returns a complete brain dict.
    db_credentials overrides connection info (for live DB instead of dump).
    """
    with open(api_path, "r", encoding="utf-8") as f:
        raw_api = json.load(f)

    brain = normalize_api_brain(raw_api)

    # ── inject DB info ──
    if db_credentials:
        brain["database"] = db_credentials
        brain["db_schema"] = {}   # will be fetched live at runtime

    if db_path and os.path.exists(db_path):
        db_info = analyze_db_file(db_path)
        brain["db_schema"]   = db_info["schema"]
        brain["db_raw_dump"] = db_info.get("raw_dump", "")

        # only set type if no credentials were provided
        if not db_credentials:
            brain["database"]["type"] = db_info["type"]

    brain.setdefault("db_schema", {})
    return brain


# ─────────────────────────────────────────────────────
# CLI helper
# ─────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys
    api_file = sys.argv[1] if len(sys.argv) > 1 else "agent.brain.json"
    db_file  = sys.argv[2] if len(sys.argv) > 2 else None
    brain = build_final_brain(api_file, db_file)
    print(json.dumps(brain, indent=2))
