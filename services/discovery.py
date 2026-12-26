"""Private durable discovery backlog; capture budgets never discard discovered URLs.

Claims expire after crashes. A failing source has a shared cooldown, while other
sources continue. The oldest last-attempted source goes first even after restart.
"""

import os
from datetime import datetime, timedelta, timezone

RETRY_BASE_SEC = max(60, int(os.environ.get("COLLECTOR_RETRY_BASE_SEC", "600")))
RETRY_MAX_SEC = max(RETRY_BASE_SEC, int(os.environ.get("COLLECTOR_RETRY_MAX_SEC", "86400")))
CLAIM_SEC = 900


def enqueue(db, source: str, feed: str, items: list[dict]) -> int:
    if not items:
        return 0
    now = datetime.now(timezone.utc).isoformat()
    rows = [{"source": source, "feed": feed, "url": it["url"],
             "guid": it.get("guid"), "title": it.get("title"),
             "summary": it.get("summary"), "priority": it.get("_priority", 0),
             "first_seen": now, "next_attempt_at": now, "status": "queued"}
            for it in items]
    # Rediscovery must not reset attempts, a lease, or retry backoff.
    result = db.table("discovery_queue").upsert(
        rows, on_conflict="url", ignore_duplicates=True).execute()
    return len(result.data or [])


def ready(db, sources: list[str], limit: int, now: datetime | None = None, *,
          rank_originals: bool = False) -> list[tuple[str, list[dict]]]:
    """Bounded per-source reads, sorted by durable last attempt for fair scheduling."""
    now = now or datetime.now(timezone.utc)
    ni = now.isoformat()
    groups = []
    for source in dict.fromkeys(sources):
        # Any unexpired source failure/claim pauses that domain, including its
        # other feeds. This avoids retrying a blocked host through fresh URLs.
        paused = (db.table("discovery_queue").select("id")
                  .eq("source", source)
                  .or_("status.eq.capturing,and(status.eq.retry,cooldown.eq.true)")
                  .gt("next_attempt_at", ni).limit(1).execute().data)
        if paused:
            continue
        latest = (db.table("discovery_queue").select("last_attempt_at")
                  .eq("source", source).not_.is_("last_attempt_at", "null")
                  .order("last_attempt_at", desc=True).limit(1).execute().data)

        def due():
            return (db.table("discovery_queue").select("*").eq("source", source)
                    .in_("status", ["queued", "retry", "capturing"])
                    .lte("next_attempt_at", ni))

        oldest = (due().order("next_attempt_at").order("first_seen").order("priority", desc=True)
                  .limit(max(0, limit)).execute().data or [])
        if not oldest:
            continue
        ranked = []
        unexplored = []
        if rank_originals:
            recent = (now - timedelta(days=1)).isoformat()
            ranked = (due().gte("first_seen", recent)
                      .order("priority", desc=True).order("first_seen", desc=True)
                      .limit(limit).execute().data or [])
            unexplored = (due().is_("summary", "null").eq("attempts", 0)
                          .order("first_seen", desc=True).order("id")
                          .limit(limit).execute().data or [])
        groups.append((latest[0]["last_attempt_at"] if latest else "", source, oldest, ranked, unexplored))
    groups.sort(key=lambda group: group[0])
    ordered = []
    for offset, (_, source, oldest, ranked, unexplored) in enumerate(groups):
        if not rank_originals:
            ordered.append((source, oldest))
            continue
        # Round-robin distributes these slots across sources, including when a
        # source has only one turn. An old retry and a title-only candidate
        # each get one opportunity in five if there are eligible candidates.
        rows, used = [], set()
        for index in range(limit):
            slot = (int(now.timestamp() // 600) + offset + index * len(groups)) % 5
            lane = ranked
            if slot == 0:
                lane = unexplored
            elif slot == 1:
                lane = oldest
            row = next((r for pool in (lane, ranked, oldest, unexplored) for r in pool
                        if r["id"] not in used), None)
            if row is None:
                break
            used.add(row["id"])
            rows.append(row)
        ordered.append((source, rows))
    return ordered


def claim(db, row: dict, now: datetime | None = None) -> dict | None:
    now = now or datetime.now(timezone.utc)
    claimed = (db.table("discovery_queue").update({
        "status": "capturing", "attempts": row["attempts"] + 1,
        "last_attempt_at": now.isoformat(),
        "next_attempt_at": (now + timedelta(seconds=CLAIM_SEC)).isoformat(),
    }).eq("id", row["id"]).eq("status", row["status"])
        .eq("attempts", row["attempts"]).lte("next_attempt_at", now.isoformat())
        .execute().data)
    return claimed[0] if claimed else None


def finish(db, row: dict, success: bool, now: datetime | None = None) -> bool:
    """Finish the lease and return whether to pause the host for this cycle."""
    now = now or datetime.now(timezone.utc)
    status = "captured" if success else "retry"
    reason = None
    cooldown = not success
    if not success:
        captured = (db.table("captured_posts").select("status,http_code,reason,captured_at")
                    .eq("url", row["url"]).limit(1).execute().data)
        if captured and captured[0].get("captured_at"):
            status = "captured"
        elif captured and captured[0]["status"] == "deleted" and captured[0]["http_code"] in (404, 410):
            status = "deleted"
        elif captured and (captured[0]["status"] == "deleted"
                           or captured[0].get("reason") == "image-only article media unavailable"):
            # A soft deletion or missing photo is specific to this post.
            cooldown = False
        cooldown = cooldown and status == "retry"
        reason = captured[0].get("reason") if captured else "capture failed"
    delay = min(RETRY_MAX_SEC, RETRY_BASE_SEC * 2 ** min(max(0, row["attempts"] - 1), 16))
    (db.table("discovery_queue").update({
        "status": status, "last_error": reason, "cooldown": cooldown,
        "next_attempt_at": ((now + timedelta(seconds=delay)).isoformat()
                            if status == "retry" else None),
    }).eq("id", row["id"]).eq("status", "capturing")
        .eq("attempts", row["attempts"]).execute())
    return cooldown


def resolve(db, url: str, status: str) -> None:
    """Rechecks may recover/confirm deletion without waiting for the queue lease."""
    if status not in ("captured", "deleted"):
        raise ValueError("invalid terminal discovery status")
    (db.table("discovery_queue").update({
        "status": status, "next_attempt_at": None, "last_error": None,
    }).eq("url", url).in_("status", ["queued", "retry", "capturing"]).execute())


def defer_storage(db, row: dict) -> None:
    """A shared destination outage must not impose a source-wide cooldown."""
    (db.table("discovery_queue").update({
        "status": "retry", "cooldown": False, "last_error": "archive storage unavailable",
        "next_attempt_at": (datetime.now(timezone.utc) + timedelta(seconds=RETRY_BASE_SEC)).isoformat(),
    }).eq("id", row["id"]).eq("status", "capturing").eq("attempts", row["attempts"]).execute())


def summary(db) -> dict:
    """Only aggregate counts/timestamps may be exposed through public status."""
    from services.localdb import LocalClient

    if isinstance(db, LocalClient):
        return db.discovery_summary()

    unfinished = ["queued", "retry", "capturing"]
    pending = (db.table("discovery_queue").select("id", count="exact", head=True)
               .in_("status", unfinished).execute().count)
    retries = (db.table("discovery_queue").select("id", count="exact", head=True)
               .eq("status", "retry").execute().count)
    oldest = (db.table("discovery_queue").select("first_seen")
              .in_("status", unfinished).order("first_seen").limit(1).execute().data)
    return {"queue_pending": pending or 0, "queue_retry": retries or 0,
            "queue_oldest_at": oldest[0]["first_seen"] if oldest else None}
