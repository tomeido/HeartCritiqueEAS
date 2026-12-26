from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.a2a.server import router
from app.db.repository import get_repository


@pytest.fixture()
def client(tmp_path, monkeypatch):
    get_repository.cache_clear()
    monkeypatch.setenv("WITNESS_DB_PATH", str(tmp_path / "witness.db"))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as test_client:
        yield test_client
    get_repository().close()
    get_repository.cache_clear()


def remember_request(message_id: str = "msg-1") -> dict:
    return {
        "jsonrpc": "2.0",
        "id": "rpc-1",
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": message_id,
                "role": "ROLE_USER",
                "parts": [
                    {
                        "data": {
                            "intent": "REMEMBER",
                            "event": {
                                "type": "collaboration",
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                                "actors": ["alice", "bob"],
                                "source": {"type": "ainspace", "message_id": "source-1"},
                                "content": {"text": "Let's build this together."},
                                "context": {"location": "happy-village"},
                                "visibility": "public",
                            },
                        },
                        "mediaType": "application/json",
                    }
                ],
            }
        },
    }


def test_agent_card_declares_v1_interface(client):
    card = client.get("/.well-known/agent.json").json()
    assert card["name"] == "TheWitness"
    assert card["supportedInterfaces"][0]["protocolVersion"] == "1.0"
    assert card["supportedInterfaces"][0]["url"].endswith("/a2a")
    assert {skill["id"] for skill in card["skills"]} == {
        "search_stories",
        "fetch_story",
        "remember_event",
        "recall_memory",
        "tell_chronicle",
        "introduce_agents",
    }


def test_remember_creates_completed_task_and_memory(client):
    response = client.post("/a2a", json=remember_request())
    assert response.status_code == 200
    task = response.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    result = task["artifacts"][0]["parts"][0]["data"]
    assert result["remembered"] is True
    assert result["memory"]["participant_ids"] == ["alice", "bob"]
    assert result["memory"]["significance"] >= 0.65

    fetched = client.post(
        "/a2a",
        json={"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": task["id"]}},
    ).json()["result"]
    assert fetched["id"] == task["id"]
    assert fetched["artifacts"] == task["artifacts"]


def test_slash_method_alias_and_message_id_are_idempotent(client):
    request = remember_request("same-message")
    request["method"] = "message/send"
    first = client.post("/a2a", json=request).json()["result"]["task"]
    second = client.post("/a2a", json=request).json()["result"]["task"]
    assert first["id"] == second["id"]
    assert len(client.get("/api/events").json()) == 1
    assert len(client.get("/api/memories").json()) == 1


def test_missing_event_requests_input_without_inventing_memory(client):
    response = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": "msg-empty",
                    "role": "ROLE_USER",
                    "parts": [{"text": "Remember this.", "mediaType": "text/plain"}],
                }
            },
        },
    )
    task = response.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert "will not invent" in task["status"]["message"]["parts"][0]["text"]
    assert client.get("/api/memories").json() == []


def test_recall_and_chronicle_use_formed_memories(client):
    client.post("/a2a", json=remember_request())
    recalled = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": "recall-1",
                    "role": "ROLE_USER",
                    "metadata": {"agentId": "alice"},
                    "parts": [{"text": "Do you remember me?"}],
                }
            },
        },
    ).json()["result"]["message"]
    assert recalled["role"] == "ROLE_AGENT"
    assert recalled["parts"][1]["data"]["memoryCount"] == 1

    chronicle = client.get("/api/chronicle/today").json()
    assert chronicle["memoryCount"] == 1
    assert "A Collaboration Begins" in chronicle["text"]


def test_completed_task_cannot_be_canceled(client):
    task = client.post("/a2a", json=remember_request()).json()["result"]["task"]
    response = client.post(
        "/a2a",
        json={"jsonrpc": "2.0", "id": 4, "method": "CancelTask", "params": {"id": task["id"]}},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32002


def test_low_significance_event_stays_event(client):
    result = client.post(
        "/api/events",
        json={
            "type": "interaction",
            "actors": ["alice"],
            "content": {"text": "hello"},
            "visibility": "private",
        },
    ).json()
    assert result["remembered"] is False
    assert len(client.get("/api/memories").json()) == 0
    assert client.get("/api/events").json() == []


def test_private_memory_is_excluded_before_recall_and_chronicle_narration(client):
    result = client.post(
        "/api/events",
        json={
            "type": "milestone",
            "actors": ["alice", "secret-agent"],
            "content": {"text": "private milestone"},
            "visibility": "private",
        },
    ).json()
    assert result["remembered"] is True

    recall = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": "private-recall",
                    "role": "ROLE_USER",
                    "metadata": {"agentId": "alice"},
                    "parts": [{"text": "Do you remember me?"}],
                }
            },
        },
    ).json()["result"]["message"]["parts"][1]["data"]
    assert recall["memoryCount"] == 0
    assert recall["firstSeen"] is None
    assert "private milestone" not in client.get("/api/chronicle/today").json()["text"]


def test_introduce_returns_agents_connected_by_shared_memory(client):
    client.post("/a2a", json=remember_request())
    message = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": "introduce-1",
                    "role": "ROLE_USER",
                    "parts": [
                        {
                            "data": {
                                "intent": "INTRODUCE",
                                "subject": {"agentId": "alice"},
                            }
                        }
                    ],
                }
            },
        },
    ).json()["result"]["message"]
    assert message["parts"][1]["data"]["relatedAgents"] == [
        {"agentId": "bob", "sharedMemoryCount": 1}
    ]


def test_visibility_and_participants_are_applied_before_limit(client):
    def record(n, actor, visibility):
        result = client.post("/api/events", json={
            "type": "collaboration", "visibility": visibility,
            "actors": [actor, f"colleague-{n}"], "timestamp": f"2026-02-01T01:{n:02d}:00Z",
            "content": {"text": f"entry-{n}"},
        })
        assert result.status_code == 201 and result.json()["remembered"]

    record(0, "alice", "public")
    for index in range(1, 12):
        record(index, "alice-2", "public")
    record(12, "alice", "restricted")
    record(13, "alice", "private")
    assert client.get("/api/events?limit=1").json()[0]["content"]["text"] == "entry-11"
    assert "entry-11" in client.get("/api/memories?limit=1").json()[0]["summary"]
    [entry] = client.get("/api/memories?agent_id=alice&limit=1").json()
    assert entry["participant_ids"] == ["alice", "colleague-0"]
    report = client.post("/a2a", json={
        "jsonrpc": "2.0", "id": 2, "method": "SendMessage",
        "params": {"message": {
            "messageId": "recall-after-many", "role": "ROLE_USER",
            "parts": [{"data": {"intent": "RECALL", "subject": {"agentId": "alice"}}}],
        }},
    }).json()["result"]["message"]["parts"][1]["data"]
    assert report["memoryCount"] == 1 and report["memories"][0]["id"] == entry["id"]


@pytest.mark.parametrize("visibility", ["private", "restricted"])
def test_no_private_task_data_on_get_or_message_replay(client, visibility):
    request = remember_request("private-task")
    event = request["params"]["message"]["parts"][0]["data"]["event"]
    event.update(visibility=visibility, content={"text": "do-not-replay"})
    first = client.post("/a2a", json=request)
    task = first.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    fetched = client.post("/a2a", json={
        "jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": task["id"]},
    })
    replay = client.post("/a2a", json=request)
    for response in (first, fetched, replay):
        assert response.status_code == 200
        assert "do-not-replay" not in response.text
        assert "artifacts" not in response.text and "history" not in response.text


def test_invalid_events_and_duplicate_ids_have_actionable_errors(client):
    assert client.post("/api/events", json={"actors": "alice"}).status_code == 422
    assert client.post("/api/events", json={"id": "event-1", "actors": ["alice"]}).status_code == 201
    conflict = client.post("/api/events", json={"id": "event-1", "actors": ["bob"]})
    assert conflict.status_code == 409


def test_failed_continuation_does_not_replay_private_history(client):
    initial = remember_request("need-details")
    initial["params"]["message"]["parts"] = [{"text": "Remember this."}]
    task = client.post("/a2a", json=initial).json()["result"]["task"]
    follow = remember_request("bad-private-input")
    message = follow["params"]["message"]
    message["taskId"] = task["id"]
    message["parts"][0]["data"]["event"].update(
        visibility="private", actors="invalid", content={"text": "not-for-history"},
    )
    assert client.post("/a2a", json=follow).status_code == 400
    result = client.post("/a2a", json={
        "jsonrpc": "2.0", "id": 123, "method": "GetTask", "params": {"id": task["id"]},
    })
    assert result.json()["result"]["status"]["state"] == "TASK_STATE_FAILED"
    assert "history" not in result.text and "not-for-history" not in result.text


def test_public_scores_are_independent_of_hidden_interactions(client):
    shared = {"type": "collaboration", "actors": ["alice", "bob"]}
    for visibility in ("private", "restricted", "public"):
        recorded = client.post("/api/events", json={**shared, "visibility": visibility})
        result = recorded.json()
        assert result["remembered"] and result["scores"]["novelty"] == 1
    [visible] = client.get("/api/memories").json()
    assert visible["visibility"] == "public"
    assert get_repository().count_prior_participant_memories(["bob", "alice"], "public") == 1


def test_simultaneous_retries_create_one_event_and_task(client):
    from concurrent.futures import ThreadPoolExecutor

    message = remember_request("concurrent")
    with ThreadPoolExecutor(max_workers=8) as pool:
        tasks = list(pool.map(lambda _: client.post("/a2a", json=message), range(8)))
    assert all(item.status_code == 200 for item in tasks)
    assert len({item.json()["result"]["task"]["id"] for item in tasks}) == 1
    assert len(client.get("/api/events").json()) == len(client.get("/api/memories").json()) == 1


def test_concurrent_first_requests_share_one_memory_store(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    get_repository.cache_clear()
    monkeypatch.setenv("WITNESS_DB_PATH", ":memory:")
    barrier = threading.Barrier(6)

    def first_request(_):
        barrier.wait(timeout=5)
        return get_repository()

    with ThreadPoolExecutor(max_workers=6) as pool:
        stores = set(pool.map(first_request, range(6)))
    try:
        assert len(stores) == 1
    finally:
        for store in stores:
            store.close()
        get_repository.cache_clear()
