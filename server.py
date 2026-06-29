"""
server.py
─────────────────────────────────────────────────────
Flask web server wrapper for the Universal AI Admin Agent.
Drop this file in the SAME folder as main.py and run:

    python server.py
    python server.py --api my_api.json --db dump.sql

Then open  http://localhost:5000  in your browser.
─────────────────────────────────────────────────────
"""

import sys, os, json, argparse
from pathlib import Path
from flask import Flask, request, jsonify, render_template, Response, stream_with_context
import threading

# ── make sure your existing core/ is importable ──
sys.path.insert(0, str(Path(__file__).parent))

from core.brain_analyzer import build_final_brain
from core.db_adapter     import DBAdapter
from core.tool_executor  import ToolExecutor, ReasonLogger, build_tools
from core.llm_caller     import LLMCaller
from core.prompt_builder import build_system_prompt
from main                import agent_turn, bootstrap


# ─────────────────────────────────────────────
# PARSE SAME ARGS AS main.py
# ─────────────────────────────────────────────
def parse_args():
    p = argparse.ArgumentParser(description="AI Agent Web Server")
    p.add_argument("--api",   default="agent.brain.json")
    p.add_argument("--db",    default=None)
    p.add_argument("--key",   default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--log",   default="logs/agent.reason.log")
    p.add_argument("--endpoints", default=None)
    p.add_argument("--port",  default=5000, type=int)
    p.add_argument("--host",  default="0.0.0.0")
    return p.parse_args()


# ─────────────────────────────────────────────
# BOOTSTRAP AGENT (once at startup)
# ─────────────────────────────────────────────
args   = parse_args()
brain, db, executor, llm, tools = bootstrap(args)
system_prompt = build_system_prompt(brain, db_schema=db.get_schema())

app = Flask(__name__)

# per-session conversation store  { session_id: [messages] }
conversations: dict[str, list] = {}
conv_lock = threading.Lock()


def get_conversation(session_id: str) -> list:
    with conv_lock:
        if session_id not in conversations:
            conversations[session_id] = [
                {"role": "system", "content": system_prompt}
            ]
        return conversations[session_id]


# ─────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────
@app.route("/")
def index():
    return render_template(
        "index.html",
        agent_name = brain.get("website", "Admin Agent"),
        base_url   = brain.get("base_url", ""),
        endpoints  = len(brain.get("capabilities", [])),
        model      = "openrouter/owl-alpha",
    )


@app.route("/api/chat", methods=["POST"])
def chat():
    data       = request.json or {}
    user_msg   = (data.get("message") or "").strip()
    session_id = data.get("session_id", "default")

    if not user_msg:
        return jsonify({"error": "Empty message"}), 400

    conv = get_conversation(session_id)
    conv.append({"role": "user", "content": user_msg})

    try:
        reply = agent_turn(conv, brain, executor, llm, tools)
        conv.append({"role": "assistant", "content": reply})
        return jsonify({"reply": reply})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/reset", methods=["POST"])
def reset():
    session_id = (request.json or {}).get("session_id", "default")
    with conv_lock:
        conversations[session_id] = [
            {"role": "system", "content": system_prompt}
        ]
    return jsonify({"ok": True})


@app.route("/api/tools", methods=["GET"])
def list_tools():
    tool_list = [
        {
            "name": t["function"]["name"],
            "desc": t["function"]["description"][:100]
        }
        for t in tools
    ]
    return jsonify({"tools": tool_list})


@app.route("/api/info", methods=["GET"])
def info():
    return jsonify({
        "website"   : brain.get("website", "?"),
        "base_url"  : brain.get("base_url", "?"),
        "endpoints" : len(brain.get("capabilities", [])),
        "db_tables" : list((brain.get("db_schema") or {}).keys())[:10],
        "model"     : "openrouter/owl-alpha",
    })


# ─────────────────────────────────────────────
# ENTRY
# ─────────────────────────────────────────────
if __name__ == "__main__":
    print(f"\n🌐 Agent web UI starting on http://{args.host}:{args.port}")
    print(f"   Brain : {args.api}")
    print(f"   Tools : {len(tools)}\n")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
