# CFPB Complaint MCP Server

Search the [CFPB consumer complaint database](https://www.consumerfinance.gov/data-research/consumer-complaints/)
from Claude, or any other MCP client, in plain language.

- Filter complaints by company, product, issue, state and date
- Company names are fuzzy-matched, so you don't need the exact legal name
- Counts and rankings cover every matching complaint, not a sample

---

## Two ways to use this

**Option 1 — add it to an AI assistant you already use.** One command. No clone, no
`pip install`, no API key. **Most people want this.**

**Option 2 — run the chat agent in this repo.** A terminal chat loop. Needs Python, a
`pip install`, and your own OpenRouter key.

Pick one; you never need both.

---

# Option 1 — Add it to your AI assistant

## Install uv

Skip if `uv --version` already works.

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Open a new terminal afterwards so `uv` is on your `PATH`.

## Claude Code

```bash
claude mcp add cfpb -- uv run https://raw.githubusercontent.com/AliHaider20/cfpb-mcp-server/main/cfpb_server.py
```

Run `/mcp` in a session to confirm it connected. If it says
`MCP server cfpb already exists`, run `claude mcp remove cfpb` first.

## Claude Desktop

Settings -> Developer -> Edit Config, then:

```json
{
  "mcpServers": {
    "cfpb": {
      "command": "uv",
      "args": ["run", "https://raw.githubusercontent.com/AliHaider20/cfpb-mcp-server/main/cfpb_server.py"]
    }
  }
}
```

Quit Claude Desktop completely (tray icon -> Quit, not just the window) and reopen it.

If it shows as failed, replace `"uv"` with its full path — GUI apps often don't inherit
your shell's `PATH`. Find it with `which uv` or `where.exe uv`.

## Cursor, Cline, Windsurf, Zed and others

Same `mcpServers` block as above; only the config file's location differs.

## Try it

```
What are the top issues in Wells Fargo mortgage complaints since 2023?
Compare how Equifax, Experian and TransUnion resolve credit reporting complaints
Which states file the most complaints about Navient?
Show me complaint 9999997
```

Complaints are unverified consumer allegations, not findings of fact.

## Running your own copy

To point your client at a local file instead of GitHub:

```bash
git clone https://github.com/AliHaider20/cfpb-mcp-server
cd cfpb-mcp-server
claude mcp add cfpb -- uv run --no-project "$(pwd)/cfpb_server.py"
```

On Windows PowerShell, use `"$PWD\cfpb_server.py"`. Or without uv:

```bash
pip install fastmcp requests rapidfuzz
claude mcp add cfpb -- python "$(pwd)/cfpb_server.py"
```

---

# Option 2 — Run the chat agent in this repo

```bash
git clone https://github.com/AliHaider20/cfpb-mcp-server
cd cfpb-mcp-server
pip install -r requirements.txt
cp .env.example .env
```

Put your OpenRouter key in `.env` as `OPENROUTER_API_KEY`. The Langfuse keys are
optional.

```bash
python main.py
```

Ask the same questions as above. Type `exit` or `quit` to stop.

| Variable | Description |
|----------|-------------|
| `OPENROUTER_API_KEY` | OpenRouter key — **required** |
| `LANGFUSE_SECRET_KEY` | Langfuse secret key — optional |
| `LANGFUSE_PUBLIC_KEY` | Langfuse public key — optional |
| `LANGFUSE_BASE_URL` | Langfuse host (default: `https://us.cloud.langfuse.com`) |

---

# Tools

| Tool | Description |
|------|-------------|
| `fetch_complaints` | Search with filters, returns a page of records |
| `complaint_stats` | Totals and breakdowns across all matching complaints |
| `fetch_complaint_by_id` | Fetch a single complaint by ID |
| `valid_filter_values` | List the exact values a filter field accepts |
| `find_company` | Look up how a company is named in the database |

Also exposed as a resource: `cfpb://values/{field}`, for clients that read resources.
