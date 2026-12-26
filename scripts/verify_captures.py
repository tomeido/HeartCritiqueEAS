#!/usr/bin/env python3
"""비공개 캡처의 manifest·원문·미디어·오프라인 사본 해시를 검사한다."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.preservation import CAPTURE_ROOT, verify_capture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="로컬 디렉터리를 명시해 검증 (기본값은 CAPTURE_ROOT)")
    parser.add_argument("--manifest", help="manifest 상대 경로")
    parser.add_argument("--sha256", help="DB에 저장된 manifest SHA256")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.limit <= 10000:
        parser.error("limit은 1~10000")
    if args.sha256 and not args.manifest:
        parser.error("--sha256은 --manifest와 함께 사용")
    if args.manifest:
        paths = [args.manifest]
    else:
        root = args.root or CAPTURE_ROOT
        paths = [str(p.relative_to(root)) for p in sorted(
            root.glob("versions/*/*/manifest.json"), key=lambda p: p.stat().st_mtime_ns)[-args.limit:]]
    reports = []
    for ref in paths:
        try:
            result = verify_capture(ref, expected_sha256=args.sha256, root=args.root)
        except (OSError, KeyError, ValueError, TypeError) as error:
            result = {"valid": False, "errors": [type(error).__name__], "objects_verified": 0}
        reports.append({"manifest": ref, **result})
    valid = bool(reports) and all(r["valid"] for r in reports)
    print(json.dumps({"valid": valid, "checked": len(reports), "captures": reports}, ensure_ascii=False, indent=2))
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
