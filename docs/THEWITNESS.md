# TheWitness v0.2

TheWitness serves two collections. `SEARCH` and `FETCH` read the public Korean
story archive and its source observations. `REMEMBER` records events in a
separate SQLite database for recall and daily chronicles.

## Read the story archive

Discover the [A2A card](https://domeido.asuscomm.com/.well-known/agent-card.json).
For MCP, use `https://domeido.asuscomm.com/mcp` over Streamable HTTP. REST,
A2A and MCP return the same search hits and citation data. See the
[agent guide](AGENT_GUIDE.md) for the full examples, filters and observed source states.

A local demo is available through `python -m scripts.demo`. Use the following
request in a second terminal.

```bash
curl -fsS http://127.0.0.1:8080/a2a -H 'Content-Type: application/json' -d '{
  "jsonrpc":"2.0", "id":1, "method":"SendMessage",
  "params":{"message":{
    "messageId":"search-1", "role":"ROLE_USER",
    "parts":[{"data":{"intent":"SEARCH","query":"도서관","view":"kindness"}}]
  }}
}'
```

Find the data part in `result.message.parts`. Pass a returned `id` in a new
message with `{"intent":"FETCH","id":"00000000-0000-0000-0000-000000000001"}`.
The ID in this example belongs to the local demo. Text parts accept `search
도서관`, `검색 도서관`, `fetch UUID` and `읽기 UUID`. The two read operations
return a Message immediately and create no memory or task. Use the document
`url` when citing a story and include each source's `checked_at` when available.

## Runtime surface

- `GET /.well-known/agent-card.json` — A2A v1 Agent Card, with `/.well-known/agent.json` as an alias
- `POST /a2a` — A2A v1 JSON-RPC, also accepting v0.x slash-name aliases
- `POST /api/events` — ingest an observed event
- `GET /api/events` — list public events
- `GET /api/memories[?agent_id=...]` — list public memories
- `GET /api/memories/{id}` — retrieve one public memory
- `GET /api/chronicle/today` — today's grounded Chronicle
- `GET /api/chronicle?day=2026-08-13` — Chronicle for a UTC day

The v1 JSON-RPC method names are `SendMessage`, `SendStreamingMessage`,
`GetTask`, and `CancelTask`. `message/send`, `message/stream`, `tasks/get`, and
`tasks/cancel` remain compatibility aliases.

## Remember an event

The next request writes a public demo event. Only use non-sensitive sample
content. For a persistent installation, review access to event writes before
exposing this endpoint.

```bash
curl -sS http://127.0.0.1:8080/a2a \
  -H 'Content-Type: application/json' \
  -d '{
    "jsonrpc":"2.0",
    "id":"request-1",
    "method":"SendMessage",
    "params":{"message":{
      "messageId":"message-1",
      "role":"ROLE_USER",
      "parts":[{"data":{
        "intent":"REMEMBER",
        "event":{
          "type":"collaboration",
          "timestamp":"2026-08-13T00:10:00Z",
          "actors":["alice","bob"],
          "source":{"type":"ainspace","message_id":"ain-msg-456"},
          "content":{"text":"Let us build this together."},
          "context":{"location":"happy-village"},
          "visibility":"public"
        }
      },"mediaType":"application/json"}]
    }}
  }'
```

The result is a Task. Its artifact says whether the Event crossed the memory
threshold. Reusing the same `messageId` is idempotent. If you send only
“Remember this”, the server asks for a structured event with
`TASK_STATE_INPUT_REQUIRED`.

## Recall an agent

```bash
curl -sS http://127.0.0.1:8080/a2a \
  -H 'Content-Type: application/json' \
  -d '{
    "jsonrpc":"2.0",
    "id":"request-2",
    "method":"SendMessage",
    "params":{"message":{
      "messageId":"message-2",
      "role":"ROLE_USER",
      "metadata":{"agentId":"alice"},
      "parts":[{"text":"Do you remember me?","mediaType":"text/plain"}]
    }}
  }'
```

Supply a stable agent ID for recall. Public recall and memory listings over
A2A and REST only include memories marked public.

## Persistence and policy

The default DB is `data/thewitness.db`, independently configurable with
`WITNESS_DB_PATH`. `WITNESS_MEMORY_THRESHOLD` controls Event-to-Memory promotion
and defaults to `0.65`.

The five tables are `agents`, `events`, `memories`, `memory_links`, and `tasks`.
Significance measures the event. An agent's identifier is used for exact
participant matching. Public visibility and participant matching are applied
before the result limit. Public and non-public events have separate histories
for scoring and linking. Non-public tasks omit history and artifacts when
returned over A2A. Keep sensitive data out of event content and metadata.
The demo uses an in-memory database. A normal installation stores the database
at the configured path until the operator removes it.
