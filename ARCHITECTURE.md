# Architecture

    Chat page -> /api/chat -> agent.py (Gemini) --+
    REST /api/* ----------------------------------+-> service.py / commerce.py -> rules.py -> SQLite
    AI assistants -> /mcp (mcp_server.py) --------+

One FastAPI app. All three entry points call the same functions, so they share the safety rules.
The chat agent and the eval script order through the MCP server over HTTP with the user's token.

## Safety
- The user id comes from the token, never from the model.
- Allergen, diet, city and opening checks run in code, again at preview and at order time.
- Confirmation ids work once, expire in 5 minutes and break if the cart or address changes.
- In the Genie chat the model has no place_order tool. Only a typed "yes" straight after a
  preview places the order; above ₹2,000 it takes a second "yes".
- Restaurant descriptions (where injected text was found) are never sent to the model.

## Limits
- An outside MCP client can call place_order itself; the server cannot prove a person agreed.
- A spending limit said in chat is enforced only if the model passes it as max_total.
- Chat history is in memory: one server process, lost on restart.
- SQLite on a free host is erased on redeploy.
- /api/eval/token and chat have no rate limit, so a public URL can use up the Gemini quota.

## Extras
- Past-order memory: "my usual" or "again" makes the server look up past orders in code.
- Live tracking: GET /api/orders/{id}/stream pushes status changes as server-sent events.
- Voice: the browser's speech recognition and synthesis (needs a supporting browser, e.g. Chrome).
- Group order: a random, hashed link that lasts 1 hour and closes after checkout. Friends see only the menu and shared cart. Each dish passes the host's diet and allergy rules and the friend's stated allergies. Only the host can order.
- Suggestions: time of day (IST) and live weather from Open-Meteo, falling back to time only.
