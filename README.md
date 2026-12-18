# Class Action Identifier Agent

A conversational agent that queries the CFPB consumer complaint database to identify recurring complaint patterns that may support class action research.

## What it does

- Searches the [CFPB complaint database](https://www.consumerfinance.gov/data-research/consumer-complaints/) via its public API
- Fuzzy-matches company names against the database so you don't need exact names
- Paginates automatically to retrieve all matching complaints (not just the first page)
- Traces all LLM calls via Langfuse

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
# Fill in your Langfuse keys in .env
```

## Running

```bash
python main.py
```

Then type queries at the prompt, e.g.:

```
You: Find complaints about Bank of America related to mortgage foreclosure
You: What are the most common issues reported against TransUnion?
```

Type `exit` or `quit` to stop.

## MCP tools

| Tool | Description |
|------|-------------|
| `fetch_complaints` | Search with filters, returns first page (up to 10k) |
| `fetch_all_complaints` | Same filters, auto-paginates to return everything |
| `fetch_complaint_by_id` | Fetch a single complaint by ID |

## Environment variables

| Variable | Description |
|----------|-------------|
| `LANGFUSE_SECRET_KEY` | Langfuse secret key |
| `LANGFUSE_PUBLIC_KEY` | Langfuse public key |
| `LANGFUSE_BASE_URL` | Langfuse host (default: `https://us.cloud.langfuse.com`) |
