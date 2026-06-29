"""
setup_wizard.py
───────────────
Interactive wizard that creates an agent.brain.json from user input.
Useful when the user doesn't have an existing API JSON.

Run: python setup_wizard.py
"""

import json
import sys
from pathlib import Path


def wizard():
    print("\n" + "═" * 55)
    print("  🧠  AI Admin Agent — Setup Wizard")
    print("═" * 55)
    print("Answer the prompts to create your agent.brain.json\n")

    brain = {
        "website":      "",
        "base_url":     "",
        "auth_header":  "",
        "capabilities": [],
        "database":     {},
        "documents":    []
    }

    brain["website"]  = _ask("Website / platform name", "My Platform")
    brain["base_url"] = _ask("Base API URL", "http://localhost")
    auth = _ask("Auth header value (leave blank if none)", "")
    if auth:
        brain["auth_header"] = auth

    # ── DB ──
    print("\n── Database ──")
    db_type = _choice("Database type", ["mysql","postgresql","sqlite","none"])
    if db_type != "none":
        brain["database"]["type"] = db_type
        if db_type == "sqlite":
            brain["database"]["path"] = _ask("SQLite file path", "database.db")
        else:
            brain["database"]["host"]     = _ask("Host", "localhost")
            brain["database"]["name"]     = _ask("Database name", "mydb")
            brain["database"]["user"]     = _ask("DB user", "root")
            brain["database"]["password"] = _ask("DB password", "")

    # ── Endpoints file ──
    print("\n── Endpoints File ──")
    ep_file = _ask("Endpoints JSON file path (blank to skip)", "")
    if ep_file and Path(ep_file).exists():
        with open(ep_file, "r", encoding="utf-8") as f:
            ep_data = json.load(f)
        extra_caps = ep_data if isinstance(ep_data, list) else ep_data.get("capabilities", [])
        brain["capabilities"].extend(extra_caps)
        print(f"  ✅ Loaded {len(extra_caps)} endpoints from {ep_file}")
    elif ep_file:
        print(f"  ⚠️  File not found: {ep_file} — skipped")
        # ── Documents ──
        print("\n── Knowledge Documents ──")
        print("Paths to local doc/txt files the agent can read (blank to skip):")
        while True:
            d = input("  File path (blank to stop): ").strip()
            if not d:
                break
            brain["documents"].append(d)

    # ── Save ──
    out = Path("agent.brain.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(brain, f, indent=2)

    print(f"\n✅  Saved to {out.resolve()}")
    print(f"    {len(brain['capabilities'])} endpoints configured")
    print(f"\nNow run:  python main.py\n")


def _ask(prompt: str, default: str = "") -> str:
    val = input(f"{prompt} [{default}]: ").strip()
    return val if val else default

def _choice(prompt: str, options: list) -> str:
    opts = " / ".join(f"[{i+1}]{o}" for i,o in enumerate(options))
    while True:
        raw = input(f"{prompt} ({opts}): ").strip()
        if raw in options:
            return raw
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw)-1]
        print(f"  Pick one of: {options}")


if __name__ == "__main__":
    wizard()
