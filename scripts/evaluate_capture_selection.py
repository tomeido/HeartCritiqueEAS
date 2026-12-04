#!/usr/bin/env python3
"""Blind, offline comparison on verified originals from a local DB checkpoint."""
import argparse
import hashlib
import json
import random
import sqlite3
import sys
from collections import defaultdict
from itertools import zip_longest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.originality import evaluate
from services.preservation import verify_capture

GENRES = ("제작·창작", "사용·비교", "여행·현장", "생활·요리", "공익·안전·목격", "문화·유머", "기타")


def private_json(path, value):
    # An existing review or completed label sheet must never be overwritten.
    with path.open("x", encoding="utf-8") as stream:
        path.chmod(0o600)
        json.dump(value, stream, ensure_ascii=False, indent=2)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def sample(checkpoint, root, output, size=200, seed=20261121):
    from contextlib import closing

    if size < 20:
        raise ValueError("at_least_20_candidates_required")
    root = root.resolve(strict=True)
    uri = checkpoint.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
    rng = random.Random(seed)
    groups = defaultdict(list)
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT id,coalesce(feed,source) AS board,value_score,
            capture_manifest_path AS manifest,capture_manifest_sha256 AS manifest_sha,
            coalesce(length(body_text),0) AS characters FROM captured_posts
            WHERE captured_at IS NOT NULL AND capture_manifest_sha256 IS NOT NULL
            AND capture_manifest_path IS NOT NULL""")
        for row in rows:
            band = "zero" if not row["value_score"] else "low" if row["value_score"] < 4 else "high"
            # Distinguish a caption/picture from other short texts within each
            # board and original value band. Full hashes are checked at draw time.
            shape = "text"
            if row["characters"] < 100:
                manifest_path = (root / row["manifest"]).resolve()
                if not manifest_path.is_relative_to(root):
                    raise ValueError("manifest_outside_store")
                try:
                    media = load(manifest_path)["media"]
                except (OSError, ValueError, KeyError):
                    continue
                shape = "short_media" if any(item["state"] == "saved" for item in media) else "short_text"
            groups[(row["board"], band, shape)].append(row)
        strata = list(sorted(groups))
        rng.shuffle(strata)
        for stratum in strata:
            group = groups[stratum]
            group.sort(key=lambda row: row["id"])
            rng.shuffle(group)
        cards, key = [], []
        for batch in zip_longest(*(groups[stratum] for stratum in strata)):
            for row in batch:
                if row is None:
                    continue
                ref = row["manifest"]
                if not verify_capture(ref, row["manifest_sha"], root=root)["valid"]:
                    continue
                manifest = load(root / ref)
                text_row = db.execute("SELECT title,body_text FROM captured_posts WHERE id=?",
                                      (row["id"],)).fetchone()
                body = text_row["body_text"] or ""
                if digest(body) != manifest["article_text_sha256"]:
                    continue  # text was moved or differs from the verified snapshot
                saved_media = sum(m["state"] == "saved" for m in manifest["media"])
                if not body.strip() and not saved_media:
                    continue
                title = text_row["title"] or ""
                decision = evaluate(title, body, len(manifest["media"]))
                card_id = digest(f"{seed}:{row['id']}")[:20]
                cards.append({"id": card_id, "title": title, "body": body,
                              "saved_images": saved_media,
                              "offline_copy": str(Path(ref).parent / "index.html")})
                key.append({"id": card_id, "baseline": row["value_score"] or 0,
                            "candidate": decision.score, "selected": decision.selected})
                if len(cards) == size:
                    break
            if len(cards) == size:
                break
    if len(cards) != size:
        raise ValueError(f"verified_sample_too_small:{len(cards)}")
    rng.shuffle(cards)
    fingerprint = digest(json.dumps(sorted(key, key=lambda k: k["id"]), sort_keys=True))
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    private_json(output / "cards.json", {"sample": fingerprint,
        "instructions": "보관한 글의 원작성 단서와 정보·재미를 독립적으로 평가하세요. "
                        "사진 중심 글은 지정한 보존 디렉터리에서 offline_copy를 열고 판정하세요.",
        "cards": cards})
    private_json(output / "answer-key.json", {"sample": fingerprint, "ranking": key})
    for reader in ("a", "b"):
        private_json(output / f"reviewer-{reader}.json", {"sample": fingerprint, "reviewer": "",
            "rubric": "0 잡음·재전재, 1 불확실·부분적, 2 다시 읽을 만한 원글. "
                      "genre는 genres 중 하나. repost는 재전재 여부(true/false).",
            "genres": GENRES, "ratings": [
                {"id": c["id"], "grade": None, "genre": None, "repost": None} for c in cards]})
    return {"verified_sample": size, "picture_only": sum(not c["body"] and c["saved_images"] > 0 for c in cards),
            "selected_by_new_policy": sum(r["selected"] for r in key), "reader_labels_pending": True}


def compare(key, labels_a, labels_b):
    key_rows = key["ranking"]
    if len({r["id"] for r in key_rows}) != len(key_rows) or len(key_rows) < 20:
        raise ValueError("invalid_answer_key")
    ids = {r["id"] for r in key_rows}
    baseline = sorted(key_rows, key=lambda r: (-r["baseline"], r["id"]))[:20]
    selected = sorted((r for r in key_rows if r["selected"]), key=lambda r: (-r["candidate"], r["id"]))[:20]
    results = []
    reviewers = set()
    for sheet in (labels_a, labels_b):
        name = str(sheet.get("reviewer") or "").strip()
        if not name or name in reviewers or key["sample"] != sheet.get("sample"):
            raise ValueError("two_independent_reviewers_on_same_sample_required")
        reviewers.add(name)
        ratings = {r["id"]: r for r in sheet["ratings"]}
        if len(sheet["ratings"]) != len(ids) or set(ratings) != ids or any(
                type(r["grade"]) is not int or r["grade"] not in (0, 1, 2) or r["genre"] not in GENRES
                or type(r.get("repost")) is not bool or (r["repost"] and r["grade"] == 2)
                for r in ratings.values()):
            raise ValueError("complete_valid_ratings_required")
        def metrics(rows):
            relevant = [ratings[r["id"]] for r in rows if ratings[r["id"]]["grade"] == 2]
            return {"top_count": len(rows), "readable_originals": len(relevant),
                    "readable_genres": len({r["genre"] for r in relevant}),
                    "reposts": sum(ratings[r["id"]]["repost"] for r in rows)}
        old, new = metrics(baseline), metrics(selected)
        passes = (len(selected) == 20 and new["readable_originals"] >= old["readable_originals"] + 3
                  and new["readable_genres"] >= old["readable_genres"] and new["reposts"] <= old["reposts"])
        results.append({"old": old, "new": new, "passes": passes})
    return {"reviewers": results, "passes": all(r["passes"] for r in results)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    generate = actions.add_parser("sample", help="write private blind cards and two empty label sheets")
    generate.add_argument("--db-checkpoint", type=Path, required=True, help="SQLite checkpoint with inline bodies")
    generate.add_argument("--root", type=Path, required=True, help="matching private local captures")
    generate.add_argument("--output", type=Path, required=True, help="new private directory")
    generate.add_argument("--size", type=int, default=200)
    generate.add_argument("--seed", type=int, default=20261121)
    report = actions.add_parser("compare")
    report.add_argument("--key", type=Path, required=True)
    report.add_argument("--reviewers", type=Path, nargs=2, required=True)
    args = parser.parse_args()
    if args.action == "sample":
        result = sample(args.db_checkpoint, args.root, args.output, args.size, args.seed)
    else:
        result = compare(load(args.key), *(load(p) for p in args.reviewers))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
