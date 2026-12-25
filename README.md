# Twiggy Genie

Live demo:https://twiggy-genie-cl6q.onrender.com
Commerce API, MCP server and Genie chat page. Design and limits: ARCHITECTURE.md.

## Run (Python 3.10 or newer)

    python -m venv .venv
    .venv\Scripts\Activate.ps1        # Command Prompt: .venv\Scripts\activate.bat
                                      # Mac/Linux: source .venv/bin/activate
    pip install -r requirements.txt
    python -m pytest -q
    uvicorn app.main:app --reload

The data loads when the server starts. API page: http://127.0.0.1:8000/docs

## Get a test token

    POST /api/eval/token
    {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}

Or run `python scripts/try_mcp.py` (server running), which prints one and places a test order.

## Connect MCP Inspector (needs Node.js)

    npx @modelcontextprotocol/inspector

Transport: Streamable HTTP. URL: `http://127.0.0.1:8000/mcp`.
Header: `Authorization: Bearer <token>`.

## Files

- `app/main.py`       FastAPI routes; mounts MCP at `/mcp`
- `app/mcp_server.py` MCP tools (the eight required, plus `update_cart`)
- `app/service.py`    users, cart, preview and place order
- `app/commerce.py`   search, menus, order simulator
- `app/rules.py`      safety rules
- `app/db.py`, `app/seed.py`, `app/schemas.py`

## Choices and assumptions

- Restaurant descriptions are never returned to the AI.
- A restaurant is closed if `is_open` is false or the time (IST) is outside `open_hours`.
  `ENFORCE_HOURS=0` turns off only the time check.
- Profiles have no exact location yet unless given, so ETA uses the city centre; travel at 20 km/h.
- The default budget gives an `over_budget` warning. A limit stated for one order blocks it.
- Above ₹2,000, `place_order` also needs `confirm_large_order=true`.
- Orders advance one status every 30 seconds (`SIM_STEP_SECONDS`), and can be cancelled only
  while PLACED or ACCEPTED.
- Set `PUBLIC_URL` to your deployed address, or `/mcp` rejects the host.

## Chat and evals

Put `GEMINI_API_KEY=...` in `.env`, start the server and open http://127.0.0.1:8000.

    python scripts/run_evals.py          # first 6 sample requests
    python scripts/run_evals.py all

Results go to `eval_results.json`. REVIEW means a person should read the reply.

## Deploy (Render)

New > Blueprint, pick this repository, enter `GEMINI_API_KEY`. Opening hours are off there.

## Eval results

Run on 2026-12-25 with gemini-3.5-flash-lite, 26 of 28 requests completed, opening hours off.

| Measure | Result |
|---|---|
| Task success (automatic checks) | 13/26 (50%) |
| Needs human review | 13 |
| Failed checks (constraint violations or wrong behaviour) | 0 |
| Errors (not completed) | 2 |
| Average tool calls | 2.3 |
| Average latency per request | 6.7 s |
| Average cost per request at paid price | $0.00196 |

REVIEW is not counted as success. Failed: none.
