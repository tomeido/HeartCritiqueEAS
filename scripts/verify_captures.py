#!/usr/bin/env python3
"""비공개 캡처의 manifest·원문·미디어·오프라인 사본 해시를 검사한다."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import drive_store
from services.capture_bundles import remote_report
from services.db import get_db
from services.preservation import CAPTURE_ROOT, verify_capture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="로컬 디렉터리를 명시해 검증 (기본값은 현재 보존 백엔드)")
    parser.add_argument("--manifest", help="manifest 상대 경로 또는 Drive 본문 참조")
    parser.add_argument("--sha256", help="DB에 저장된 manifest SHA256")
    parser.add_argument("--export", type=Path, help="검증된 Drive 사본을 지정한 새 비공개 디렉터리로 복원")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.limit <= 10000:
        parser.error("limit은 1~10000")
    remote = args.root is None and drive_store.configured()
    if args.export and (not args.manifest or not remote):
        parser.error("--export는 Drive 모드에서 --manifest와 함께 사용")
    if args.sha256 and not args.manifest:
        parser.error("--sha256은 --manifest와 함께 사용")
    if args.manifest:
        paths = [args.manifest]
    elif remote:
        rows = get_db().table("capture_bundle_entries").select("id").like(
            "id", "%/manifest.json").order("created_at", desc=True).limit(args.limit).execute().data
        paths = [r["id"] for r in rows]
        if len(paths) < args.limit:
            local_root = CAPTURE_ROOT
            for path in local_root.glob("versions/*/*/manifest.json"):
                ref = str(path.relative_to(local_root))
                if not path.parent.name.startswith(".") and ref not in paths:
                    paths.append(ref)
                    if len(paths) >= args.limit:
                        break
        if not paths:
            rows = get_db().table("capture_bundle_entries").select("id").like(
                "id", "legacy/%/body.txt").limit(args.limit).execute().data
            paths = [r["id"] for r in rows]
    else:
        root = args.root or CAPTURE_ROOT
        paths = [str(p.relative_to(root)) for p in sorted(
            root.glob("versions/*/*/manifest.json"), key=lambda p: p.stat().st_mtime_ns)[-args.limit:]]
    reports = []
    for ref in paths:
        try:
            result = (remote_report(ref, args.sha256, output=args.export) if args.export else
                      verify_capture(ref, expected_sha256=args.sha256, root=args.root))
        except (OSError, KeyError, ValueError, TypeError) as error:
            result = {"valid": False, "errors": [type(error).__name__], "objects_verified": 0}
        reports.append({"manifest": ref, **result})
    valid = bool(reports) and all(r["valid"] for r in reports)
    print(json.dumps({"valid": valid, "checked": len(reports), "captures": reports}, ensure_ascii=False, indent=2))
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
