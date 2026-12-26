"""Small SQLite repository for TheWitness' five MVP tables.

It deliberately uses a separate database from the legacy application. A2A is
the communication layer; this repository is the durable memory layer.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from app.db.models import Memory, WitnessEvent, utc_now


DDL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS agents (
  id TEXT PRIMARY KEY,
  name TEXT,
  agent_card_url TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  actor_ids TEXT NOT NULL,
  content TEXT NOT NULL,
  source TEXT NOT NULL,
  context TEXT NOT NULL,
  visibility TEXT NOT NULL,
  content_hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_witness_events_occurred ON events(occurred_at DESC);

CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  summary TEXT NOT NULL,
  body TEXT,
  memory_type TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  significance REAL NOT NULL,
  novelty REAL NOT NULL,
  persistence REAL NOT NULL,
  impact REAL NOT NULL,
  relationship_change REAL NOT NULL,
  community_relevance REAL NOT NULL,
  confidence REAL NOT NULL,
  visibility TEXT NOT NULL,
  source_event_ids TEXT NOT NULL,
  participant_ids TEXT NOT NULL,
  observed TEXT NOT NULL,
  inferred TEXT NOT NULL,
  generated TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  archived INTEGER NOT NULL DEFAULT 0,
  archive_tx_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_witness_memories_occurred ON memories(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_witness_memories_significance ON memories(significance DESC);

CREATE TABLE IF NOT EXISTS memory_links (
  source_memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  target_memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  relationship TEXT NOT NULL,
  confidence REAL NOT NULL DEFAULT 1.0,
  created_at TEXT NOT NULL,
  PRIMARY KEY(source_memory_id, target_memory_id, relationship)
);

CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  context_id TEXT NOT NULL,
  message_id TEXT NOT NULL UNIQUE,
  intent TEXT NOT NULL,
  state TEXT NOT NULL,
  input TEXT NOT NULL,
  result TEXT,
  artifacts TEXT NOT NULL DEFAULT '[]',
  history TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_witness_tasks_updated ON tasks(updated_at DESC);
"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


class WitnessRepository:
    def __init__(self, path: str | None = None):
        self.path = path or os.environ.get("WITNESS_DB_PATH", "data/thewitness.db")
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(DDL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def writing(self):
        """같은 프로세스의 중복 요청이 이벤트와 기억 사이의 중간 상태를 읽지 않게 한다."""
        with self._lock:
            yield

    def upsert_agents(self, event: WitnessEvent) -> None:
        now = utc_now().isoformat()
        with self._lock:
            for actor in event.actors:
                self._conn.execute(
                    """INSERT INTO agents(id,name,agent_card_url,first_seen,last_seen)
                       VALUES(?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                         name=COALESCE(excluded.name, agents.name), last_seen=excluded.last_seen""",
                    (actor.id, actor.name, None, now, now),
                )
            self._conn.commit()

    def insert_event(self, event: WitnessEvent) -> tuple[dict[str, Any], bool]:
        payload = (
            event.id,
            event.type,
            event.timestamp.isoformat(),
            _json([actor.id for actor in event.actors]),
            _json(event.content),
            _json(event.source),
            _json(event.context),
            event.visibility,
            event.hash,
            utc_now().isoformat(),
        )
        with self._lock:
            try:
                self._conn.execute(
                    """INSERT INTO events
                       (id,type,occurred_at,actor_ids,content,source,context,visibility,content_hash,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    payload,
                )
                self._conn.commit()
                created = True
                row = self._conn.execute("SELECT * FROM events WHERE id=?", (event.id,)).fetchone()
            except sqlite3.IntegrityError:
                self._conn.rollback()
                created = False
                row = self._conn.execute(
                    "SELECT * FROM events WHERE content_hash=?", (event.hash,)
                ).fetchone()
                if row is None:
                    raise ValueError("Event id already used by a different event")
        return self._event_row(row), created

    def get_memory_for_event(self, event_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT * FROM memories WHERE EXISTS (
                       SELECT 1 FROM json_each(source_event_ids) WHERE value = ?
                   ) ORDER BY created_at DESC LIMIT 1""",
                (event_id,),
            ).fetchone()
        return self._memory_row(row) if row else None

    def insert_memory(self, memory: Memory) -> dict[str, Any]:
        s = memory.scores
        with self._lock:
            self._conn.execute(
                """INSERT INTO memories
                   (id,title,summary,body,memory_type,occurred_at,created_at,significance,
                    novelty,persistence,impact,relationship_change,community_relevance,
                    confidence,visibility,source_event_ids,participant_ids,observed,inferred,
                    generated,content_hash,archived,archive_tx_id)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    memory.id,
                    memory.title,
                    memory.summary,
                    memory.body,
                    memory.memory_type,
                    memory.occurred_at.isoformat(),
                    memory.created_at.isoformat(),
                    s.significance,
                    s.novelty,
                    s.persistence,
                    s.impact,
                    s.relationship_change,
                    s.community_relevance,
                    memory.confidence,
                    memory.visibility,
                    _json(memory.source_event_ids),
                    _json(memory.participant_ids),
                    _json(memory.observed),
                    _json(memory.inferred),
                    _json(memory.generated),
                    memory.content_hash,
                    int(memory.archived),
                    memory.archive_tx_id,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM memories WHERE id=?", (memory.id,)).fetchone()
        return self._memory_row(row)

    def list_memories(
        self,
        *,
        participant_id: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
        public_only: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if public_only:
            clauses.append("visibility='public'")
        if participant_id is not None:
            clauses.append("EXISTS (SELECT 1 FROM json_each(participant_ids) WHERE value = ?)")
            params.append(participant_id)
        if since:
            clauses.append("occurred_at>=?")
            params.append(since)
        if until:
            clauses.append("occurred_at<?")
            params.append(until)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memories{where} ORDER BY occurred_at DESC, id LIMIT ?",  # noqa: S608
                (*params, min(max(limit, 1), 500)),
            ).fetchall()
        return [self._memory_row(row) for row in rows]

    def get_memory(self, memory_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
        return self._memory_row(row) if row else None

    def list_events(self, limit: int = 100, *, public_only: bool = False) -> list[dict[str, Any]]:
        where = " WHERE visibility='public'" if public_only else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM events{where} ORDER BY occurred_at DESC, id LIMIT ?",
                (min(max(limit, 1), 500),),
            ).fetchall()
        return [self._event_row(row) for row in rows]

    def count_prior_participant_memories(self, participant_ids: list[str], visibility: str) -> int:
        """공개 점수에서 비공개 활동을 유추할 수 없도록 같은 범위의 기억만 센다."""
        wanted = set(participant_ids)
        if not wanted:
            return 0
        marks = ",".join("?" for _ in wanted)
        with self._lock:
            return self._conn.execute(
                f"""SELECT count(*) FROM memories WHERE visibility = ? AND (
                    SELECT count(DISTINCT value) FROM json_each(participant_ids)
                    WHERE value IN ({marks})
                ) = ?""",
                (visibility, *wanted, len(wanted)),
            ).fetchone()[0]

    def find_latest_link_candidate(
        self, participant_ids: list[str], exclude_id: str, visibility: str
    ) -> dict[str, Any] | None:
        if not participant_ids:
            return None
        marks = ",".join("?" for _ in participant_ids)
        with self._lock:
            row = self._conn.execute(
                f"""SELECT * FROM memories WHERE visibility = ? AND id != ? AND EXISTS (
                    SELECT 1 FROM json_each(participant_ids) WHERE value IN ({marks})
                ) ORDER BY occurred_at DESC, id LIMIT 1""",
                (visibility, exclude_id, *participant_ids),
            ).fetchone()
        return self._memory_row(row) if row else None

    def add_memory_link(
        self, source_id: str, target_id: str, relationship: str, confidence: float = 0.75
    ) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT OR IGNORE INTO memory_links
                   (source_memory_id,target_memory_id,relationship,confidence,created_at)
                   VALUES(?,?,?,?,?)""",
                (source_id, target_id, relationship, confidence, utc_now().isoformat()),
            )
            self._conn.commit()

    def create_task(
        self,
        *,
        task_id: str,
        context_id: str,
        message_id: str,
        intent: str,
        state: str,
        input_data: dict[str, Any],
        history: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = utc_now().isoformat()
        with self._lock:
            self._conn.execute(
                """INSERT INTO tasks
                   (id,context_id,message_id,intent,state,input,result,artifacts,history,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task_id,
                    context_id,
                    message_id,
                    intent,
                    state,
                    _json(input_data),
                    None,
                    "[]",
                    _json(history),
                    now,
                    now,
                ),
            )
            self._conn.commit()
        return self.get_task(task_id)

    def update_task(
        self,
        task_id: str,
        *,
        state: str,
        result: dict[str, Any] | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        assignments = ["state=?", "updated_at=?"]
        params: list[Any] = [state, utc_now().isoformat()]
        for column, value in (("result", result), ("artifacts", artifacts), ("history", history)):
            if value is not None:
                assignments.append(f"{column}=?")
                params.append(_json(value))
        params.append(task_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE tasks SET {','.join(assignments)} WHERE id=?",  # noqa: S608
                params,
            )
            self._conn.commit()
        return self.get_task(task_id)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return self._task_row(row) if row else None

    def get_task_by_message_id(self, message_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE message_id=?", (message_id,)
            ).fetchone()
        return self._task_row(row) if row else None

    @staticmethod
    def _event_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "type": row["type"],
            "timestamp": row["occurred_at"],
            "actors": json.loads(row["actor_ids"]),
            "content": json.loads(row["content"]),
            "source": json.loads(row["source"]),
            "context": json.loads(row["context"]),
            "visibility": row["visibility"],
            "hash": row["content_hash"],
        }

    @staticmethod
    def _memory_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "summary": row["summary"],
            "body": row["body"],
            "memory_type": row["memory_type"],
            "occurred_at": row["occurred_at"],
            "created_at": row["created_at"],
            "significance": row["significance"],
            "scores": {
                key: row[key]
                for key in (
                    "novelty",
                    "persistence",
                    "impact",
                    "relationship_change",
                    "community_relevance",
                )
            },
            "confidence": row["confidence"],
            "visibility": row["visibility"],
            "source_event_ids": json.loads(row["source_event_ids"]),
            "participant_ids": json.loads(row["participant_ids"]),
            "observed": json.loads(row["observed"]),
            "inferred": json.loads(row["inferred"]),
            "generated": json.loads(row["generated"]),
            "content_hash": row["content_hash"],
            "archived": bool(row["archived"]),
            "archive_tx_id": row["archive_tx_id"],
        }

    @staticmethod
    def _task_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "contextId": row["context_id"],
            "messageId": row["message_id"],
            "intent": row["intent"],
            "status": {"state": row["state"], "timestamp": row["updated_at"]},
            "input": json.loads(row["input"]),
            "result": json.loads(row["result"]) if row["result"] else None,
            "artifacts": json.loads(row["artifacts"]),
            "history": json.loads(row["history"]),
            "createdAt": row["created_at"],
        }


_initialization_lock = threading.Lock()


@lru_cache(maxsize=1)
def _repository() -> WitnessRepository:
    return WitnessRepository()


def get_repository() -> WitnessRepository:
    # lru_cache는 첫 요청 여러 개가 동시에 들어오면 생성자를 여러 번 실행한다.
    # 특히 :memory: 는 연결마다 별개 DB라서 읽기와 쓰기가 서로 보이지 않게 된다.
    with _initialization_lock:
        return _repository()


get_repository.cache_clear = _repository.cache_clear

