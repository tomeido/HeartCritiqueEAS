"""Private archive byte counts for the public source dashboard."""

import asyncio
import logging
from datetime import datetime, timezone

from services import drive_store
from services.preservation import CAPTURE_ROOT, _store_bytes

logger = logging.getLogger(__name__)
_legacy_bytes = None
_measured_at = None


async def measure_legacy_storage():
    global _legacy_bytes, _measured_at
    while True:
        try:
            _legacy_bytes = await asyncio.to_thread(_store_bytes, CAPTURE_ROOT)
        except FileNotFoundError:
            _legacy_bytes = 0 if not CAPTURE_ROOT.exists() else None
        except OSError as exc:
            logger.info("보존 파일 사용량 확인 지연 (%s)", type(exc).__name__)
            _legacy_bytes = None
        _measured_at = datetime.now(timezone.utc).isoformat()
        await asyncio.sleep(900)


def snapshot():
    status = drive_store.get_status()
    if drive_store.configured():
        # Drive bundles are compressed, transferred and verified in memory.
        # Explicit recovery exports and pre-migration files have a separate lifecycle.
        status = {**status, "local_temp_bytes": 0, "local_temp_limit_bytes": 128 * 1024**2,
                  "legacy_local_bytes": _legacy_bytes, "local_measured_at": _measured_at}
    return status
