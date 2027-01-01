# Class Action Signal Finder

Finds early, checkable signs that many people were harmed the same way by the same
company, using only free public data, and checks whether anyone has already sued.

It has three parts:

- **MCP servers**, one per data source. Use them from Claude or any other MCP client,
  or through the agent below.
- **A research agent** (`main.py`) you can ask questions in plain language.
- **A daily sweep** (`sweep.py`) that collects new signals from every source, scores
  each company and writes a ranked list of leads.

Everything it finds is an allegation, a report, a notice or a filing, never a finding
of wrongdoing. Each number comes from the source's own count and each claim cites a
record you can check.

---

## Sources

| Source | Server | What it shows | Key |
|---|---|---|---|
| CFPB consumer complaints | `cfpb_server.py` | complaints about banks, lenders, credit bureaus and debt collectors | none |
| FCC + FTC Do Not Call | `tcpa_server.py` | robocall, spam text and junk fax complaints (TCPA) | `FTC_API_KEY` (free, [api.data.gov](https://api.data.gov/signup/)) |
| NHTSA | `nhtsa_server.py` | vehicle complaints, recalls and defect investigations | none |
| openFDA | `openfda_server.py` | drug and device adverse events; drug, device and food recalls | optional `OPENFDA_API_KEY` |
| SEC EDGAR | `sec_server.py` | restatements (8-K Item 4.02), late filings, auditor and executive changes | `SEC_USER_AGENT` (your name and email; SEC requires it) |
| State Attorneys General + HHS | `breach_server.py` | data breach notices from Washington (residents affected), California, and the federal HHS health breach list (people affected nationally) | none |
| CPSC | `cpsc_server.py` | consumer product recalls: hazards, injuries, units, remedies | none |
| GDELT | `gdelt_server.py` | worldwide news coverage and daily volume, last 3 months | none |
| CourtListener | hosted by Free Law Project | federal dockets: has anyone already sued? | `COURTLISTENER_API_TOKEN` (free, [courtlistener.com](https://www.courtlistener.com/help/api/rest/)) |

---

## Setup

```bash
git clone https://github.com/AliHaider20/cfpb-mcp-server
cd cfpb-mcp-server
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`:

| Variable | Needed for |
|---|---|
| `OPENROUTER_API_KEY` | the chat agent (**required** for `main.py`) |
| `COURTLISTENER_API_TOKEN` | the already-sued check and CourtListener tools; without it they are skipped |
| `FTC_API_KEY` | FTC Do Not Call complaints |
| `SEC_USER_AGENT` | SEC EDGAR, e.g. `"Jane Doe jane@example.com"` |
| `OPENFDA_API_KEY` | optional; raises openFDA's limit from 1,000 to 120,000 calls a day |
| `LANGFUSE_*` | optional tracing of agent runs |

---

## The research agent

```bash
python main.py
```

Ask in plain language. Type `exit` to stop.

```
Is anything brewing with Impella heart pumps?
Which companies reported data breaches this month, and has anyone sued them?
Has Super Micro Computer restated its financials or changed auditors?
How many robocall complaints name 217-863-7210 this year?
What are the top issues in Wells Fargo mortgage complaints since 2023?
```

The agent picks sources by the kind of harm, takes every number from the source's own
count, cites record ids, asks you when a company name is ambiguous, and checks
CourtListener before calling anything a new lead.

## The daily sweep

```bash
python sweep.py                     # last 7 days
python sweep.py --days 30 --court-top 10 --news-top 5
```

It writes `reports/sweep-YYYY-MM-DD.md` (ranked leads with the reason behind every
point and links to the evidence) and a `.json` with the same data. Every run is also
saved to `reports/history.sqlite`, so each report marks **NEW** leads, shows each
score's change since the last earlier day, and opens with a "New since last run"
section. Re-running the same day rebuilds the same report.

**Signals collected**

| Signal | Source | Severity |
|---|---|---|
| 8-K Item 4.02 (earlier financial statements can't be relied on) | SEC EDGAR | 3 |
| Class I recall (drug, device, food) | openFDA | 3 |
| Consumer product recall | CPSC | 3 |
| Health data breach report (500+ people) | HHS | 3 |
| Breach notice (3 if health or financial data) | state AGs | 2–3 |
| Defect investigation opened | NHTSA | 2 |
| Complaint spike: 100+ complaints and 1.5x the previous window | CFPB | 1 |

**Score** = severity × 10 + 5 × log10(size) + momentum (3 × spike ratio, capped) +
10 for each extra source naming the same company. Then two checks on the top leads:

- **News** (`--news-top`, default 5): a GDELT news spike of 2x or more, on at least 10
  articles in the last week, adds up to 18 points.
- **Already sued** (`--court-top`, default 10): a lead already sued in federal court
  (CourtListener) is halved, because a filed case is late or crowded.

Sources publish late: CFPB holds complaints up to 15 days, openFDA and CPSC post
recalls weekly, and HHS posts breach reports about five weeks after they are filed. The
sweep shifts or widens those windows so recent gaps don't read as drops or silence;
the history keeps the wider windows from repeating leads as new. A failing source is
reported and the rest of the sweep still runs.

**Run it every day** (Windows):

```powershell
schtasks /Create /SC DAILY /ST 07:00 /TN ClassActionSweep /TR "python \"C:\path\to\repo\sweep.py\""
```

or with cron: `0 7 * * * cd /path/to/repo && python sweep.py`.

## Back-test the scoring

```bash
python evaluate.py                                  # 1st of each month, 2026-06 to 2026-10
python evaluate.py --dates 2026-09-01,2026-10-01 --n 5
```

For each past date it replays the sweep, then asks CourtListener whether the top-N and
bottom-N leads were sued in federal court within 90 days. It writes
`reports/eval-YYYY-MM-DD.md` and `.json`. Each lookup takes at least 13 seconds because
of CourtListener's rate limit, so the default run (80 lookups) takes about 20 minutes.

First result (Dec 2026): the top 8 leads were later sued 16 times out of 40, the bottom
8 only 5 out of 40, and the top group led on every date. Most of that gap comes from
the kind of signal: the top slots are mostly Class I recalls from large device makers
that are sued often anyway, while the bottom slots are small breach notices. Breach
leads alone were too few to tell. CFPB spikes replay less honestly, because complaints
published since the as-of date inflate past counts.

---

## Use the servers from your own AI assistant

Each server is a single file with its dependencies declared inline, so
[uv](https://docs.astral.sh/uv/) can run it without a `pip install`:

```bash
claude mcp add cfpb -- uv run --no-project "$(pwd)/cfpb_server.py"
claude mcp add nhtsa -- uv run --no-project "$(pwd)/nhtsa_server.py"
claude mcp add sec -e SEC_USER_AGENT="Jane Doe jane@example.com" -- uv run --no-project "$(pwd)/sec_server.py"
```

For Claude Desktop, Cursor, Cline, Windsurf or Zed, add the same command to the
`mcpServers` block of the client's config:

```json
{
  "mcpServers": {
    "cfpb": { "command": "uv", "args": ["run", "--no-project", "/path/to/repo/cfpb_server.py"] }
  }
}
```

The CFPB server also runs straight from GitHub:
`claude mcp add cfpb -- uv run https://raw.githubusercontent.com/AliHaider20/cfpb-mcp-server/main/cfpb_server.py`.

---

## Tests

```bash
python -m pytest -q
```

Unit tests need no network. `CFPB_LIVE=1` adds a live CFPB check.

## Limits worth knowing

- **Rate limits:** CourtListener search allows 5 requests a minute, so the already-sued
  check takes about 13 seconds per lead. GDELT allows one request every 5 seconds and
  often throttles a connection for minutes; the news check then stops and the report
  says so. The FTC demo key allows 10 calls a day. The HHS list takes about 15 seconds
  to download and is cached for a day.
- **Coverage:** the court check covers federal dockets only. Maine's breach list blocks
  automated access and is not used. HHS totals can count one incident twice when a
  business associate and its clients both report it. CPSC search matches recall titles
  only, and there is no public API for CPSC injury reports. NHTSA investigations name
  the vehicle only in free text, so they don't join other signals about the same company.
- **Allegations:** complaints, adverse event reports, breach notices and news are
  unverified. A lead is a reason to look closer, not proof.
