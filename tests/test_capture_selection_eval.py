import pytest

from scripts.evaluate_capture_selection import GENRES, compare


def test_two_complete_reviews_and_top20_acceptance():
    key = {"sample": "same", "ranking": [
        {"id": str(i), "baseline": 40-i, "candidate": i, "selected": True} for i in range(40)]}
    sheet = {"sample": "same", "ratings": [
        {"id": str(i), "grade": 2 if i >= 20 else 1, "genre": GENRES[i % 3], "repost": False}
        for i in range(40)]}
    a, b = dict(sheet, reviewer="A"), dict(sheet, reviewer="B")
    assert compare(key, a, b)["passes"]
    with pytest.raises(ValueError, match="independent"):
        compare(key, a, a)
    with pytest.raises(ValueError, match="ratings"):
        compare(key, a, dict(b, ratings=sheet["ratings"][1:]))
    for row in key["ranking"]:
        row["selected"] = int(row["id"]) >= 25
    assert not compare(key, a, b)["passes"]
