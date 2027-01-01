"""Private durable discovery backlog; capture budgets never discard discovered URLs.

Claims expire after crashes. A failing source has a shared cooldown, while other
sources continue. The oldest last-attempted source goes first even after restart.
"""

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from services.article_content import MISSING_ARTICLE
from services.originality import KINDNESS_PRIORITY, kindness_lead

RETRY_BASE_SEC = max(60, int(os.environ.get("COLLECTOR_RETRY_BASE_SEC", "600")))
RETRY_MAX_SEC = max(RETRY_BASE_SEC, int(os.environ.get("COLLECTOR_RETRY_MAX_SEC", "86400")))
CLAIM_SEC = 900
_LEAD_WINDOW = timedelta(days=14)
_PREVIEW_PAGE = 500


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


def prioritize_queued_leads(db, sources: list[str], now: datetime | None = None) -> int:
    """At startup, raise priority for recent unclaimed leads without resetting retries."""
    now = now or datetime.now(timezone.utc)
    since = (now - _LEAD_WINDOW).isoformat()
    updated = 0
    for source in dict.fromkeys(sources):
        offset = 0
        while True:
            # Newly queued rows have next_attempt_at == first_seen. Bound the
            # read by the (source, status, next_attempt_at) index and keep the
            # cursor independent of the priority updated below.
            page = (db.table("discovery_queue").select("id,title,summary,priority")
                    .eq("source", source).eq("status", "queued").eq("attempts", 0)
                    .gte("next_attempt_at", since).lte("next_attempt_at", now.isoformat())
                    .gte("first_seen", since)
                    .order("next_attempt_at").order("first_seen").order("id")
                    .range(offset, offset + _PREVIEW_PAGE - 1).execute().data or [])
            ids = [row["id"] for row in page if row["priority"] < KINDNESS_PRIORITY
                   and kindness_lead(row.get("title"), row.get("summary"))]
            for start in range(0, len(ids), 100):
                result = (db.table("discovery_queue").update({"priority": KINDNESS_PRIORITY})
                          .in_("id", ids[start:start + 100]).eq("status", "queued")
                          .eq("attempts", 0).lt("priority", KINDNESS_PRIORITY).execute())
                updated += len(result.data or [])
            if len(page) < _PREVIEW_PAGE:
                break
            offset += len(page)
    return updated


def ready(db, sources: list[str], limit: int, now: datetime | None = None, *,
          rank_originals: bool = False, recover_failed: bool = False) -> list[tuple[str, list[dict]]]:
    """Bounded per-source reads, sorted by durable last attempt for fair scheduling."""
    now = now or datetime.now(timezone.utc)
    ni = now.isoformat()
    groups = []
    for source in dict.fromkeys(sources):
        # Keep host failures/claims shared across feeds. Before the distinction
        # between markup and host errors, a single unparseable post could block
        # every board for a day. Keep that URL's backoff but release the host.
        paused = (db.table("discovery_queue").select("id")
                  .eq("source", source)
                  .or_("status.eq.capturing,and(status.eq.retry,cooldown.eq.true,"
                       f"or(last_error.is.null,last_error.neq.{MISSING_ARTICLE}))")
                  .gt("next_attempt_at", ni).limit(1).execute().data)
        if paused:
            continue
        latest = (db.table("discovery_queue").select("last_attempt_at")
                  .eq("source", source).not_.is_("last_attempt_at", "null")
                  .order("last_attempt_at", desc=True, nullsfirst=False).limit(1).execute().data)

        def due():
            return (db.table("discovery_queue").select("*").eq("source", source)
                    .in_("status", ["queued", "retry", "capturing"])
                    .lte("next_attempt_at", ni))

        # next_attempt_at <= now excludes NULLs. Match the local index order so
        # a small budget needn't sort the entire domain backlog.
        oldest = (due().order("next_attempt_at", nullsfirst=True).order("first_seen", nullsfirst=True)
                  .order("priority", desc=True, nullsfirst=False)
                  .limit(max(0, limit)).execute().data or [])
        if not oldest:
            continue
        ranked = []
        unexplored = []
        storage_retries = []
        if rank_originals:
            recent = (now - timedelta(days=1)).isoformat()
            since = (now - _LEAD_WINDOW).isoformat()
            ranked = (due().gte("next_attempt_at", since).gte("first_seen", since)
                      .or_(f"first_seen.gte.{recent},priority.gte.{KINDNESS_PRIORITY}")
                      .order("priority", desc=True).order("first_seen", desc=True)
                      .limit(limit).execute().data or [])
            unexplored = (due().is_("summary", "null").eq("attempts", 0)
                          .order("first_seen", desc=True, nullsfirst=False).order("id", nullsfirst=True)
                          .limit(limit).execute().data or [])
            if recover_failed:
                storage_retries = (db.table("discovery_queue").select("*")
                                   .eq("source", source).eq("status", "retry")
                                   .in_("last_error", ["capture artifact storage failed", "archive storage unavailable"])
                                   .lte("next_attempt_at", ni).order("next_attempt_at", nullsfirst=True)
                                   .limit(limit).execute().data or [])
        groups.append((latest[0]["last_attempt_at"] if latest else "", source, oldest, ranked,
                       unexplored, storage_retries))
    groups.sort(key=lambda group: group[0])
    ordered = []
    for offset, (_, source, oldest, ranked, unexplored, storage_retries) in enumerate(groups):
        if not rank_originals:
            ordered.append((source, oldest))
            continue
        # Round-robin distributes these slots across sources, including when a
        # source has only one turn. An old retry and a title-only candidate
        # each get one opportunity in five if there are eligible candidates.
        rows, used = [], set()
        for index in range(limit):
            slot = (int(now.timestamp() // 600) + offset + index) % 5
            lane = ranked
            if slot == 0:
                lane = unexplored
            elif slot == 1:
                lane = oldest
            elif slot == 2 and storage_retries:
                lane = storage_retries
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


@dataclass(frozen=True)
class AttemptResult:
    status: str
    pause_source: bool
    pause_feed: bool


def finish_attempt(db, row: dict, success: bool, now: datetime | None = None) -> AttemptResult:
    """Distinguish an individual listing's markup from a site-wide failure."""
    now = now or datetime.now(timezone.utc)
    status = "captured" if success else "retry"
    reason = None
    cooldown = not success
    pause_feed = False
    if not success:
        captured = (db.table("captured_posts").select("status,http_code,reason,captured_at")
                    .eq("url", row["url"]).limit(1).execute().data)
        if captured and captured[0].get("captured_at"):
            status = "captured"
        elif captured and captured[0]["status"] == "deleted" and captured[0]["http_code"] in (404, 410):
            status = "deleted"
        elif (captured and captured[0]["status"] == "error" and captured[0]["http_code"] == 200
              and captured[0].get("reason") == MISSING_ARTICLE):
            # One board can have different markup from the rest of this host.
            # Retain the URL backoff. Challenge/denied responses still pause the host.
            pause_feed = True
            cooldown = False
        elif captured and (captured[0]["status"] == "deleted"
                           or captured[0].get("reason") in ("image-only article media unavailable",
                                                           "capture artifact storage failed")):
            # A missing photo or local write failure is not a host outage.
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
    return AttemptResult(status, cooldown, pause_feed)


def finish(db, row: dict, success: bool, now: datetime | None = None) -> bool:
    """Return the source cooldown for callers that only need scheduling."""
    return finish_attempt(db, row, success, now).pause_source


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
