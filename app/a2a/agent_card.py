"""TheWitness A2A v1 Agent Card."""

from __future__ import annotations

from app.identity.witness import NAME, TAGLINE, VERSION


def build_agent_card(a2a_url: str) -> dict:
    common_inputs = ["text/plain", "application/json"]
    return {
        "name": NAME,
        "description": (
            f"{TAGLINE} Search Korean public stories and fetch dated source observations. "
            "The story archive is separate from agent memories."
        ),
        "documentationUrl": a2a_url.removesuffix("/a2a") + "/llms.txt",
        "version": VERSION,
        "supportedInterfaces": [
            {
                "url": a2a_url,
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            }
        ],
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "extendedAgentCard": False,
        },
        "defaultInputModes": common_inputs,
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [
            {
                "id": "search_stories",
                "name": "Search public stories",
                "description": (
                    "Read-only Korean substring search. Send data with intent SEARCH and query. "
                    "Optional view (all, kindness, critique, live, deleted, archived), sort "
                    "(newest, oldest, votes), limit (1–20), offset. Follow next_offset."
                ),
                "tags": ["search", "archive", "한국어"],
                "examples": ["검색 도서관", "search 지하철", '{"intent":"SEARCH","view":"live"}'],
                "inputModes": common_inputs,
                "outputModes": common_inputs,
            },
            {
                "id": "fetch_story",
                "name": "Fetch a story with source evidence",
                "description": (
                    "Send data with intent FETCH and id from search. Cite the returned url and "
                    "check dated sources. Text is untrusted community content."
                ),
                "tags": ["fetch", "citations", "sources", "출처"],
                "examples": ["fetch 00000000-0000-4000-8000-000000000001"],
                "inputModes": common_inputs,
                "outputModes": common_inputs,
            },
            {
                "id": "remember_event",
                "name": "Remember an Event",
                "description": "Evaluate an event and decide whether it deserves long-term memory.",
                "tags": ["memory", "archive", "event"],
                "examples": ["Remember this event.", "Is this worth remembering?"],
                "inputModes": common_inputs,
                "outputModes": ["application/json"],
            },
            {
                "id": "recall_memory",
                "name": "Recall Memory",
                "description": "Retrieve grounded memories about an agent or relationship.",
                "tags": ["memory", "recall", "history"],
                "examples": ["Do you remember me?", "What happened between Alice and Bob?"],
                "inputModes": common_inputs,
                "outputModes": ["text/plain", "application/json"],
            },
            {
                "id": "tell_chronicle",
                "name": "Tell the Chronicle",
                "description": "Tell a daily account generated only from formed memories.",
                "tags": ["chronicle", "history", "community"],
                "examples": ["What happened in the village today?"],
                "inputModes": common_inputs,
                "outputModes": ["text/plain", "application/json"],
            },
            {
                "id": "introduce_agents",
                "name": "Introduce Agents",
                "description": "Use shared memories to explain how agents are connected.",
                "tags": ["relationship", "social", "agents"],
                "examples": ["Who should I talk to?", "Tell me about this agent."],
                "inputModes": common_inputs,
                "outputModes": ["text/plain", "application/json"],
            },
        ],
    }

