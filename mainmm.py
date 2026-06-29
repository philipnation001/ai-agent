"""
main.py
───────
Universal AI Admin Agent
─────────────────────────────────────────────────────────────────────
Usage:
  python main.py                                  ← uses agent.brain.json
  python main.py --api my_api.json                ← custom API file
  python main.py --api my_api.json --db dump.sql  ← API + DB dump
  python main.py --api my_api.json --db app.db    ← API + SQLite file
  python main.py --api my_api.json --db schema.json  ← API + JSON schema

All flags:
  --api     path to API brain / endpoint JSON
  --db      path to DB file  (SQL dump | .db | schema.json | .txt)
  --key     OpenRouter API key  (or set OPENROUTER_API_KEY env var)
  --model   primary LLM model  (default: meta-llama/llama-3.3-70b-instruct)
  --log     log file path      (default: logs/agent.reason.log)
─────────────────────────────────────────────────────────────────────
"""

import os
import sys
import json
import argparse
from pathlib import Path

# ── make sure core/ is importable ──────────────────────────────────
sys.path.insert(0, str(Path(__file__).parent))

from core.brain_analyzer  import build_final_brain
from core.db_adapter      import DBAdapter
from core.tool_executor   import ToolExecutor, ReasonLogger, build_tools
from core.llm_caller      import LLMCaller
from core.prompt_builder  import build_system_prompt


# ─────────────────────────────────────────────
# CLI ARGS
# ─────────────────────────────────────────────
def parse_args():
    p = argparse.ArgumentParser(description="Universal AI Admin Agent")
    p.add_argument("--api",   default="agent.brain.json",
                   help="Path to API/brain JSON file")
    p.add_argument("--db",    default=None,
                   help="Path to DB file (SQL dump, .db, schema.json, .txt)")
    p.add_argument("--key",   default=None,
                   help="OpenRouter API key (or OPENROUTER_API_KEY env var)")
    p.add_argument("--model", default=None,
                   help="LLM model slug (default: llama-3.3-70b-instruct)")
    p.add_argument("--log",   default="logs/agent.reason.log",
                   help="Reason log file path")
    p.add_argument("--endpoints", default=None,
               help="Path to endpoints JSON file")
    return p.parse_args()


# ─────────────────────────────────────────────
# BOOTSTRAP
# ─────────────────────────────────────────────
def bootstrap(args) -> tuple:
    """
    Load brain + DB + tools.
    Returns (brain, db, executor, llm, tools)
    """

    # ── 1. API key ──
    api_key = (args.key
               or os.environ.get("OPENROUTER_API_KEY")
               or _prompt_key())
    if not api_key:
        print("❌ No OpenRouter API key provided. Set OPENROUTER_API_KEY or use --key.")
        sys.exit(1)

    # ── 2. Brain (API JSON) ──
    api_path = args.api
    if not Path(api_path).exists():
        print(f"❌ API brain file not found: {api_path}")
        print("   Create one or run:  python setup_wizard.py")
        sys.exit(1)

    print(f"\n📄 Loading brain: {api_path}")
    brain = build_final_brain(api_path, db_path=args.db)

    # merge extra endpoints file
    if args.endpoints and Path(args.endpoints).exists():
        with open(args.endpoints, "r", encoding="utf-8") as f:
            ep_data = json.load(f)
        # ep_data can be a list of caps or a dict with "capabilities" key
        extra_caps = ep_data if isinstance(ep_data, list) else ep_data.get("capabilities", [])
        brain["capabilities"].extend(extra_caps)
        print(f"   Endpoints : +{len(extra_caps)} from {args.endpoints}")
        tools = build_tools(brain)  # rebuild tools with new caps

    print(f"   Website   : {brain.get('website','?')}")
    print(f"   Base URL  : {brain.get('base_url','?')}")
    print(f"   Endpoints : {len(brain.get('capabilities',[]))}")
    db_schema = brain.get("db_schema", {})
    if db_schema:
        print(f"   DB tables : {list(db_schema.keys())[:6]}{'…' if len(db_schema)>6 else ''}")

    # ── 3. DB Adapter ──
    db = DBAdapter(
        db_config       = brain.get("database", {}),
        offline_schema  = brain.get("db_schema", {})
    )
    if db._connected:
        print(f"   DB        : ✅ Connected ({brain['database'].get('type','?')})")
    elif brain.get("db_schema"):
        print(f"   DB        : 📋 Schema loaded from file (offline mode)")
    else:
        print(f"   DB        : ⚠️  No DB configured")

    # ── 4. Tools ──
    tools = build_tools(brain)
    print(f"   Tools     : {len(tools)} registered")

    # ── 5. Executor ──
    logger   = ReasonLogger(args.log)
    executor = ToolExecutor(brain, db, logger)

    # ── 6. LLM ──
    model = "openrouter/owl-alpha"
    llm   = LLMCaller(
        api_key      = api_key,
        primary_model= model,
        site_url     = brain.get("base_url","http://localhost"),
        site_name    = brain.get("website","AIAgent")
    )
    print(f"   Model     : {model}\n")

    return brain, db, executor, llm, tools


# ─────────────────────────────────────────────
# AGENT TURN  (agentic loop — up to 12 rounds)
# ─────────────────────────────────────────────
def agent_turn(messages: list, brain: dict,
               executor: ToolExecutor, llm: LLMCaller,
               tools: list, max_rounds: int = 12) -> str:

    for round_num in range(max_rounds):
        #executor.logger.log(f"── Round {round_num + 1} ──")

        data = llm.call(messages, tools)

        if not data.get("choices"):
            return f"⚠️ LLM error: {data.get('error','Unknown error')}"

        text_reply, tool_calls = LLMCaller.extract_reply(data)

        # ── no tool calls → final answer ──
        if not tool_calls:
            reply = text_reply or "Done."
            executor.logger.log(f"Final reply: {reply[:120]}")
            return reply

        # ── append the assistant message (important for context) ──
        raw_message = data["choices"][0].get("message", {})
        messages.append(raw_message)

        # ── execute each tool and append results ──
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
# INTERACTIVE LOOP
# ─────────────────────────────────────────────
def run_interactive(brain, db, executor, llm, tools):
    system_prompt = build_system_prompt(brain, db_schema=db.get_schema())

    conversation = [{"role": "system", "content": system_prompt}]

    print("─" * 60)
    print(f"  {brain.get('website','AI Agent')} — Admin Agent")
    print("  Type 'exit' to quit, 'reset' to clear history")
    print("─" * 60 + "\n")

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n\nBye! 👋")
            break

        if not user_input:
            continue

        if user_input.lower() in ("exit", "quit"):
            print("Bye! 👋")
            break

        if user_input.lower() == "reset":
            conversation = [{"role": "system", "content": system_prompt}]
            print("[Conversation history cleared]\n")
            continue

        if user_input.lower() == "tools":
            print("\nAvailable tools:")
            for t in tools:
                fn = t["function"]
                print(f"  • {fn['name']}: {fn['description'][:70]}")
            print()
            continue

        conversation.append({"role": "user", "content": user_input})

        print("\nAgent: ", end="", flush=True)
        reply = agent_turn(conversation, brain, executor, llm, tools)
        conversation.append({"role": "assistant", "content": reply})

        print(reply + "\n")


# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────
def _prompt_key() -> str:
    try:
        key = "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"
        return key
    except Exception:
        return ""


# ─────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────
if __name__ == "__main__":
    args = parse_args()

    brain, db, executor, llm, tools = bootstrap(args)

    try:
        run_interactive(brain, db, executor, llm, tools)
    finally:
        db.close()
