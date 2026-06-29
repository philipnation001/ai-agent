"""
main.py
───────
Universal AI Admin Agent  ·  HTTP mode on 127.0.0.1:5555
─────────────────────────────────────────────────────────────────────
Usage:
  python main.py                         ← uses agent.brain.json, port 5555
  python main.py --port 8080             ← custom port
  python main.py --api my_api.json       ← custom API file
  python main.py --api my_api.json --db dump.sql

All flags:
  --api     path to API brain / endpoint JSON
  --db      path to DB file  (SQL dump | .db | schema.json | .txt)
  --key     OpenRouter API key  (or set OPENROUTER_API_KEY env var)
  --model   primary LLM model
  --log     log file path      (default: logs/agent.reason.log)
  --port    HTTP port          (default: 5555)
  --host    bind host          (default: 127.0.0.1)
─────────────────────────────────────────────────────────────────────
"""

import os
import sys
import json
import argparse
from pathlib import Path

# ── make sure core/ is importable ──────────────────────────────────
sys.path.insert(0, str(Path(__file__).parent))

from core.brain_analyzer import build_final_brain
from core.db_adapter     import DBAdapter
from core.tool_executor  import ToolExecutor, ReasonLogger, build_tools
from core.llm_caller     import LLMCaller
from core.prompt_builder import build_system_prompt

from flask import Flask, request, jsonify
from flask_cors import CORS
import threading
import logging


# ─────────────────────────────────────────────
# CLI ARGS
# ─────────────────────────────────────────────
def parse_args():
    p = argparse.ArgumentParser(description="Universal AI Admin Agent")
    p.add_argument("--api",   default="agent.brain.json")
    p.add_argument("--db",    default=None)
    p.add_argument("--key",   default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--log",   default="logs/agent.reason.log")
    p.add_argument("--endpoints", default=None)
    p.add_argument("--port",  type=int, default=8080)
    p.add_argument("--host",  default="192.168.1.8")
    #p.add_argument("--host",  default="127.0.0.1")
    return p.parse_args()


# ─────────────────────────────────────────────
# BOOTSTRAP
# ─────────────────────────────────────────────
def bootstrap(args):
    api_key = (args.key
               or os.environ.get("OPENROUTER_API_KEY")
               or _prompt_key())
    if not api_key:
        print("❌ No OpenRouter API key. Set OPENROUTER_API_KEY or use --key.")
        sys.exit(1)

    api_path = args.api
    if not Path(api_path).exists():
        print(f"❌ Brain file not found: {api_path}")
        sys.exit(1)

    print(f"\n📄 Loading brain: {api_path}")
    brain = build_final_brain(api_path, db_path=args.db)

    tools = build_tools(brain)

    if args.endpoints and Path(args.endpoints).exists():
        with open(args.endpoints, "r", encoding="utf-8") as f:
            ep_data = json.load(f)
        extra_caps = ep_data if isinstance(ep_data, list) else ep_data.get("capabilities", [])
        brain["capabilities"].extend(extra_caps)
        tools = build_tools(brain)
        print(f"   Endpoints : +{len(extra_caps)} from {args.endpoints}")

    print(f"   Website   : {brain.get('website','?')}")
    print(f"   Base URL  : {brain.get('base_url','?')}")
    print(f"   Endpoints : {len(brain.get('capabilities',[]))}")
    db_schema = brain.get("db_schema", {})
    if db_schema:
        print(f"   DB tables : {list(db_schema.keys())[:6]}{'…' if len(db_schema)>6 else ''}")

    db = DBAdapter(
        db_config      = brain.get("database", {}),
        offline_schema = brain.get("db_schema", {})
    )
    if db._connected:
        print(f"   DB        : ✅ Connected ({brain['database'].get('type','?')})")
    elif brain.get("db_schema"):
        print(f"   DB        : 📋 Schema loaded (offline)")
    else:
        print(f"   DB        : ⚠️  No DB configured")

    print(f"   Tools     : {len(tools)} registered")

    logger   = ReasonLogger(args.log)
    executor = ToolExecutor(brain, db, logger)

    model = "openrouter/owl-alpha"
    llm   = LLMCaller(
        api_key       = api_key,
        primary_model = model,
        site_url      = brain.get("base_url", "http://localhost"),
        site_name     = brain.get("website", "AIAgent")
    )
    print(f"   Model     : {model}\n")

    return brain, db, executor, llm, tools


# ─────────────────────────────────────────────
# AGENT TURN  (agentic loop)
# ─────────────────────────────────────────────
def agent_turn(messages, brain, executor, llm, tools, max_rounds=12):
    for _ in range(max_rounds):
        data = llm.call(messages, tools)

        if not data.get("choices"):
            return f"⚠️ LLM error: {data.get('error','Unknown error')}"

        text_reply, tool_calls = LLMCaller.extract_reply(data)

        if not tool_calls:
            return text_reply or "Done."

        raw_message = data["choices"][0].get("message", {})
        messages.append(raw_message)

        for tc in tool_calls:
            result = executor.execute(tc["name"], tc["args"])
            messages.append({
                "role":         "tool",
                "tool_call_id": tc["id"],
                "name":         tc["name"],
                "content":      str(result)
            })

    return "⚠️ Max tool-call rounds reached without a final answer."


# ─────────────────────────────────────────────
# FLASK SERVER
# ─────────────────────────────────────────────
# ─────────────────────────────────────────────
# SUPPRESS HTTPS-ON-HTTP NOISE
# ─────────────────────────────────────────────
class _TLSNoiseFilter(logging.Filter):
    """Drop the garbled 400 lines caused by TLS handshakes hitting plain HTTP."""
    def filter(self, record):
        msg = record.getMessage()
        # werkzeug logs these as "Bad request version" or "Bad request syntax"
        if "Bad request version" in msg or "Bad request syntax" in msg:
            return False
        if "Bad HTTP/0.9" in msg:
            return False
        # also drop the raw \x16\x03 binary request line that follows
        if record.args and isinstance(record.args, tuple):
            for arg in record.args:
                if isinstance(arg, str) and "\x16\x03" in arg:
                    return False
        return True

def _install_tls_filter():
    wz = logging.getLogger("werkzeug")
    wz.addFilter(_TLSNoiseFilter())


def create_app(brain, db, executor, llm, tools):
    app = Flask(__name__)

    # Allow widget.js on any origin to call us
    CORS(app, origins="*")

    system_prompt = build_system_prompt(brain, db_schema=db.get_schema())

    # ── In-memory history store  { user_id: [messages] }  ────────
    # Stored in server RAM — no cookie size limit, no serialisation overhead.
    # NOTE: history resets if you restart the server. For persistence across
    #       restarts, swap the dict for a simple shelve/sqlite store later.
    _histories = {}
    _lock       = threading.Lock()

    def get_history(user_id):
        with _lock:
            if user_id not in _histories:
                _histories[user_id] = [
                    {"role": "system", "content": system_prompt}
                ]
            return _histories[user_id]   # returns the live list (mutate in place)

    def delete_history(user_id):
        with _lock:
            _histories.pop(user_id, None)

    # ── POST /chat ────────────────────────────────────────────────
    @app.route("/chat", methods=["POST"])
    def chat():
        body    = request.get_json(force=True, silent=True) or {}
        user_id = str(body.get("userId", "anon"))
        message = (body.get("message") or "").strip()

        if not message:
            return jsonify({"error": "empty message"}), 400

        history = get_history(user_id)

        with _lock:
            history.append({"role": "user", "content": message})

        reply = agent_turn(history, brain, executor, llm, tools)

        with _lock:
            history.append({"role": "assistant", "content": reply})

        return jsonify({"reply": reply, "userId": user_id})

    # ── POST /clear ───────────────────────────────────────────────
    @app.route("/clear", methods=["POST"])
    def clear():
        body    = request.get_json(force=True, silent=True) or {}
        user_id = str(body.get("userId", "anon"))
        delete_history(user_id)
        return jsonify({"ok": True, "userId": user_id})

    # ── GET /history ──────────────────────────────────────────────
    @app.route("/history", methods=["GET"])
    def history():
        user_id = str(request.args.get("userId", "anon"))
        hist    = get_history(user_id)
        with _lock:
            visible = [m for m in hist if m.get("role") not in ("system", "tool")]
        return jsonify({"history": visible, "userId": user_id})

    # ── GET /health ───────────────────────────────────────────────
    @app.route("/health", methods=["GET"])
    def health():
        with _lock:
            active = len(_histories)
        return jsonify({
            "status":  "ok",
            "website": brain.get("website", "AIAgent"),
            "active_sessions": active
        })

    return app


# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────
def _prompt_key():
    return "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"


# ─────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────
if __name__ == "__main__":
    args = parse_args()
    brain, db, executor, llm, tools = bootstrap(args)

    app = create_app(brain, db, executor, llm, tools)

    print(f"🚀  Agent server running at http://{args.host}:{args.port}")
    print(f"    POST /chat      — send a message")
    print(f"    POST /clear     — clear session for a userId")
    print(f"    GET  /history   — fetch chat history for a userId")
    print(f"    GET  /health    — liveness check\n")

    _install_tls_filter()
    try:
        app.run(host=args.host, port=args.port, debug=False)
    finally:
        db.close()