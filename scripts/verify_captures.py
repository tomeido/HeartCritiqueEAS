#!/usr/bin/env python3
"""비공개 캡처의 manifest·원문·미디어·오프라인 사본 해시를 검사한다."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.preservation import CAPTURE_ROOT, _clean_url, verify_capture


def _audit(root, paths, *, digest=None, summary=False, url=None):
    totals = {"checked": 0, "invalid": 0, "objects_verified": 0, "complete": 0, "partial": 0}
    reports = []
    for ref in paths:
        try:
            result = verify_capture(ref, expected_sha256=digest, root=root, expected_url=url)
        except (OSError, KeyError, ValueError, TypeError, AttributeError, RuntimeError) as error:
            result = {"valid": False, "errors": [type(error).__name__], "objects_verified": 0}
        totals["checked"] += 1
        totals["objects_verified"] += result["objects_verified"]
        if not result["valid"]:
            totals["invalid"] += 1
        else:
            totals[result["state"]] += 1
        if not summary:
            reports.append({"manifest": ref, **result})
    valid = totals["checked"] > 0 and not totals["invalid"]
    if summary:
        return {"valid": valid, **totals}
    return {"valid": valid, "checked": totals["checked"], "captures": reports}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="로컬 디렉터리를 명시해 검증 (기본값은 CAPTURE_ROOT)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--manifest", help="manifest 상대 경로")
    group.add_argument("--url", help="저장한 URL에 해당하는 사본 확인. - 로 표준 입력에서 읽기")
    group.add_argument("--limit", type=int, default=100)
    group.add_argument("--all", action="store_true", help="전체 버전을 검사하고 경로 없이 집계만 출력")
    parser.add_argument("--sha256", help="DB에 저장된 manifest SHA256")
    args = parser.parse_args()
    if not 1 <= args.limit <= 10000:
        parser.error("limit은 1~10000")
    if args.sha256 and not args.manifest:
        parser.error("--sha256은 --manifest와 함께 사용")
    root = args.root or CAPTURE_ROOT
    url = None
    if args.all:
        # Stream finalized versions, including directories missing their manifest.
        paths = (str((p / "manifest.json").relative_to(root)) for p in root.glob("versions/*/*")
                 if not p.name.startswith(".") and p.is_dir())
    elif args.manifest:
        paths = [args.manifest]
    elif args.url is not None:
        url = _clean_url(sys.stdin.readline().strip() if args.url == "-" else args.url)
        if not url.startswith(("https://", "http://")) or "%5Bredacted%5D" in url:
            parser.error("공개 게시판 글의 원래 주소가 필요합니다")
        folder = root / "versions" / hashlib.sha256(url.encode()).hexdigest()
        paths = sorted((str(p.relative_to(root)) for p in folder.glob("*/manifest.json")
                        if not p.parent.name.startswith(".")), reverse=True)
    else:
        paths = [str(p.relative_to(root)) for p in sorted(
            root.glob("versions/*/*/manifest.json"), key=lambda p: p.stat().st_mtime_ns)[-args.limit:]]
    report = _audit(root, paths, digest=args.sha256, summary=args.all, url=url)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
