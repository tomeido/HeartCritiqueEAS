"""Selection cues for the private original-article collection.

Only the board title and the extracted article region belong here. These
heuristics describe what a reader might learn; they do not verify authorship.
"""
from dataclasses import dataclass
import re

from services.value import assess_value


# Most Korean first-person accounts omit an explicit pronoun.
_EXPERIENCE = re.compile(
    r"직접\s*(?:찍|그린|그렸|만든|만들|다녀|써|해\s*본|조립|수리|비교)|자작|"
    r"(?:만들|찍|그리|그려|다녀오|다녀와|써|해|작업해|사용해)\s*(?:봤|보았|본)|"
    r"(?:만들었|그렸|찍었|다녀왔|겪었|목격했|조립했|장착했|고쳐봤|수리했|요리했)|"
    r"(?:사용|개발|제작|여행|조립|수리)기|(?:방문|사용|여행|수리|실사용)\s*후기"
)
_PROCESS = re.compile(
    r"과정|시행착오|비교|측정|결과|원인|단계|재료|조리법|일정|동선|"
    r"기존.{0,14}(?:차이|달라|대비)|장착|교체|튜토리얼|구성품|테스트해|실험해|"
    r"\d+(?:\.\d+)?\s*(?:시간|분간|일간|개월|km|mm|도씨|프레임)"
)
_VISUAL = re.compile(r"사진|촬영|스케치|그림|일러스트|도색|작업기|제작기|여행기|자작|완성작")
_REPOST = re.compile(r"^\s*(?:\[(?:펌|퍼옴|재업로드|펌글)\]|(?:펌글|퍼온\s*글|퍼왔습니다)\s*[:：]?)")
_BOILERPLATE = re.compile(r"(?:무단\s*(?:전재|복제)\s*(?:및|·)?\s*재배포\s*금지|ⓒ\s*연합뉴스)")


@dataclass(frozen=True)
class Selection:
    score: int
    selected: bool
    reason: str


def evaluate(title: str | None, body: str | None, media_count: int = 0) -> Selection:
    """Rank a listing preview, or decide retention after the article is read."""
    title, body = (title or "").strip(), (body or "").strip()
    text = f"{title}\n{body}"
    value = assess_value(title, body)
    signals = value["components"]

    if value["hard_negative"]:
        return Selection(0, False, "광고·거래")
    if _REPOST.match(title) or _BOILERPLATE.search(body):
        return Selection(0, False, "재전재 표식")

    experience = bool(_EXPERIENCE.search(text) or signals.get("first_person"))
    process = bool(_PROCESS.search(text))
    visual = bool(media_count and _VISUAL.search(text))
    witness = bool(signals.get("first_person") and any(
        signals.get(key) for key in ("kindness", "consumer", "evidence", "public_interest")))
    score = 3 * experience + 2 * process + visual + 3 * witness
    if witness and (body or media_count):
        return Selection(score, True, "구체적인 목격·경험")
    if experience and (visual or (process and len(body) >= 24) or len(body) >= 100):
        return Selection(score, True, "직접 경험·제작과 기록")
    if process and len(body) >= 160 and value["components"].get("news_repost") is None:
        # A detailed how-to often uses an impersonal voice throughout.
        detail_count = len(set(_PROCESS.findall(body)))
        if detail_count >= 3:
            return Selection(score + 1, True, "과정·비교·결과 설명")
    return Selection(score, False, "원글의 경험·과정 단서 부족")
