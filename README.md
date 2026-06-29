# 🧠 Universal AI Admin Agent

A self-contained AI agent that you give an API JSON + a DB file and it
instantly becomes a fully operational admin assistant for that platform.
Works for **any** web app, regardless of stack.

---

## 📁 Project Structure

```
agent_project/
├── main.py                  ← entry point
├── setup_wizard.py          ← create brain.json from scratch
├── agent.brain.json         ← your API + DB config
├── requirements.txt
├── core/
│   ├── brain_analyzer.py    ← parse API JSON + any DB file
│   ├── db_adapter.py        ← MySQL / PostgreSQL / SQLite / offline
│   ├── tool_executor.py     ← calls APIs + DB + files
│   ├── llm_caller.py        ← OpenRouter caller with retry + fallback
│   └── prompt_builder.py    ← dynamic system prompt
├── docs/                    ← knowledge files agent can read
├── logs/                    ← agent.reason.log goes here
└── uploads/                 ← put customer-uploaded DB files here
```

---

## ⚙️ Installation

```bash
pip install -r requirements.txt
```

Set your OpenRouter key:
```bash
export OPENROUTER_API_KEY=sk-or-v1-...
```

---

## 🚀 Usage

### Option A — You already have a brain JSON
```bash
python main.py --api agent.brain.json
```

### Option B — Brain JSON + SQL dump
```bash
python main.py --api agent.brain.json --db dump.sql
```

### Option C — Brain JSON + SQLite file
```bash
python main.py --api api.json --db database.sqlite3
```

### Option D — Brain JSON + JSON schema file
```bash
python main.py --api api.json --db schema.json
```

### Option E — Start from scratch with the wizard
```bash
python setup_wizard.py
python main.py
```

---

## 📐 Brain JSON Format

Your `agent.brain.json` tells the agent what it can do.
Three formats are supported automatically:

### Format 1 — Native (recommended)
```json
{
  "website": "My Platform",
  "base_url": "https://api.myapp.com",
  "auth_header": "Bearer TOKEN",
  "capabilities": [
    {
      "name": "get_users",
      "description": "List all users",
      "method": "GET",
      "endpoint": "/api/users"
    },
    {
      "name": "create_user",
      "description": "Create a user",
      "method": "POST",
      "endpoint": "/api/users",
      "body": { "email": "string", "name": "string" }
    },
    {
      "name": "get_user",
      "description": "Get one user by ID",
      "method": "GET",
      "endpoint": "/api/users/{user_id}"
    }
  ],
  "database": {
    "type": "mysql",
    "host": "localhost",
    "name": "mydb",
    "user": "root",
    "password": "secret"
  }
}
```

### Format 2 — OpenAPI 3.x (auto-detected)
Just upload your `openapi.json` directly — no conversion needed.

### Format 3 — Postman Collection v2.x (auto-detected)
Export your Postman collection and upload it directly.

---

## 🗄️ DB File Support

| File type         | Extension               | How it works                      |
|-------------------|-------------------------|-----------------------------------|
| MySQL dump        | `.sql`                  | Parses CREATE TABLE statements    |
| PostgreSQL dump   | `.sql`                  | Auto-detected from header         |
| SQLite database   | `.db` `.sqlite` `.sqlite3` | Direct connection                |
| JSON schema       | `.json`                 | Multiple formats accepted         |
| Text schema       | `.txt` `.md`            | Best-effort regex parse           |
| No DB file        | —                       | Uses credentials from brain JSON  |

When no live DB connection is available, the agent works in **offline mode**:
it knows the schema from the dump and explains what queries it would run,
but can't execute them live.

---

## 💬 What the Agent Can Do

Once running, the agent handles natural-language admin requests:

```
You: show me all users
Agent: [calls get_all_users API] Here are all 24 users...

You: deposit 500 for user 12
Agent: [calls deposit_funds with user_id=12, amount=500] Done! ✅

You: how many deposits happened this week?
Agent: [calls get_schema → query_database]
       There were 17 deposits totalling $8,430 this week.

You: approve KYC for john@example.com
Agent: [queries DB for user id, then calls approve_kyc] Done ✅

You: what can you do?
Agent: [calls describe_brain] Here's everything I can help with...
```

---

## 🏆 Competitor Analysis & How to Beat Them

### Key competitors

| Product          | What they do                              | Weakness                          |
|------------------|-------------------------------------------|-----------------------------------|
| **Dust.tt**      | AI workflows connected to APIs            | Complex setup, not SaaS-focused   |
| **Retool AI**    | AI inside Retool apps                     | Locked to Retool ecosystem        |
| **Zapier AI**    | AI in automation zaps                     | No deep DB access, per-task cost  |
| **Superblocks**  | AI-powered internal tools                 | Enterprise only, expensive        |
| **Chaindesk**    | Train chatbot on your data                | No real API action-taking         |
| **Botpress**     | Conversational AI with integrations       | Complex config, not developer-first |
| **AgentGPT**     | Autonomous GPT agent                      | No custom API integration         |

### How to win

**1. Zero-setup upload model** — competitors require you to configure connectors one by one.
Your agent: upload 1 JSON → it works. That's the core moat.

**2. Real actions, not just chat** — most "chatbot on your data" tools only answer questions.
Your agent actually calls APIs, deposits money, approves KYC, etc.

**3. Any DB, any stack** — Retool is React-only, Dust needs their SDK.
Your agent reads any SQL dump, SQLite file, or JSON schema.

**4. Per-customer isolation** — each customer gets their own brain.json + agent instance.
None of the competitors do isolated per-tenant agent deployments easily.

**5. Price** — Dust/Retool are $50-500/mo. You can offer this at $15-30/mo per agent.

### Go-to-market angle
> "Give us your API docs and your DB schema — we'll have an AI admin assistant 
>  live on your platform in under 5 minutes."

Target: SaaS founders, Laravel/PHP shops, trading platforms, fintech apps.

---

## 🔧 Configuration

### Change the LLM model
```bash
python main.py --model anthropic/claude-sonnet-4-6
python main.py --model google/gemini-2.0-flash-001
python main.py --model openai/gpt-4o
```

### Use a different API key
```bash
python main.py --key sk-or-v1-your-key-here
```

### Custom log location
```bash
python main.py --log /var/log/agent.log
```

---

## 📦 Roadmap (for your SaaS)

- [ ] Web upload UI (drag-drop brain.json + DB file)
- [ ] Per-customer subdomain  (`client.youragent.com`)
- [ ] Chat embed widget (iframe or JS snippet)
- [ ] Action audit log per customer
- [ ] Multi-tenant database (store brains in DB, not files)
- [ ] Webhook support (agent triggers on events)
- [ ] Voice input via Whisper
