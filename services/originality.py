"""Selection cues for the private original-article collection.

Only the board title and the extracted article region belong here. These
heuristics describe what a reader might learn; they do not verify authorship.
"""
from dataclasses import dataclass
import re

from services.value import AD_RE, NEWS_REPOST_RE, assess_value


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

# '선행 학습', '은인' 같은 단어만으로는 우선순위를 높이지 않는다. 제목에
# 구체적인 행동이 보이면 원문 확인 기회를 주되 보관 판단은 본문으로 다시 한다.
_HELP_ACTION = re.compile(
    r"(?:도와|구해|살려|찾아|돌려|양보해|구조해|도움을?|(?:나눔|선물)(?:\s*해)?)"
    r"\s*(?:주신|주셨|준|줬|드렸|드린)|"
    r"(?:지갑|분실물|휴대폰|가방|유실물)(?:을|를)?\s*(?:반환|돌려)|"
    r"(?:도움|나눔)을?\s*받(?:았|은)|(?:구조|양보)(?:를\s*)?(?:했|하셨)|"
    r"(?:기부|후원|헌혈|봉사\s*활동)[을를]?\s*(?:했|하셨|해\s*왔|한\s*곳|다녀왔|하고\s*(?:왔|돌아왔))|"
    r"심폐소생술(?:을)?\s*(?:했|하셨|해\s*주|실시)"
)
_HELP_REPORT = re.compile(
    r"(?:기부|후원|헌혈|봉사\s*활동|나눔).{0,16}(?:인증|후기|완료|마무리)|"
    r"(?:마지막|첫|번째)\s*헌혈"
)
_FIRST_HAND = re.compile(
    r"(?<![가-힣])(?:제(?:가|게|\s+(?:아이|가족|지갑|휴대폰|가방))|저(?:는|도|를|희|한테|에게)|"
    r"나(?:는|를|에게|한테)|내(?:가|게))|직접\s*(?:목격|봤|보았)|(?:도움|나눔)을?\s*받았습니다|"
    r"감사(?:합니다|드립니다)|고맙습니다|"
    r"(?:기부|후원|헌혈|봉사\s*활동)[을를]?\s*(?:다녀왔|하고\s*(?:돌아)?왔)(?:습니다|네요|어요)|"
    r"(?:처음|이번|올해|오늘|어제|번째|직접).{0,24}(?:기부|후원|헌혈|봉사\s*활동)"
    r"[을를]?\s*(?:한\s*곳|했|해\s*왔)"
)
# 일반 모드의 가치+삭제위험 최댓값(20)과 겹치지 않게 기존 대기열에서도 식별한다.
KINDNESS_PRIORITY = 21


def kindness_lead(title: str | None, summary: str | None) -> bool:
    """A cue to check the source, never a public category or a fact check."""
    text = f"{title or ''}\n{summary or ''}"
    return bool((_HELP_ACTION.search(text) or _HELP_REPORT.search(text)) and not (
        _REPOST.match(title or "") or _REPOST.match(summary or "") or _BOILERPLATE.search(text)
        or AD_RE.search(text) or NEWS_REPOST_RE.search(text)
    ))


def preview_priority(title: str | None, summary: str | None) -> int:
    """Keep concrete leads in the bounded pool of recent high-ranked previews."""
    score = evaluate(title, summary).score
    return score + KINDNESS_PRIORITY if kindness_lead(title, summary) else score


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
    if (len(body) >= 24 and _FIRST_HAND.search(body) and _HELP_ACTION.search(body) and not _REPOST.match(body)
            and not signals.get("ad") and not signals.get("news_repost")):
        return Selection(score + 3, True, "직접 경험한 도움·선행")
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


def wider_candidate(title, body, media_count, *, at_risk=False):
    """공개 게시판의 짧은 경험담 및 사진 글도 보관한다. 발행 기준과는 별개다."""
    title, body = (title or "").strip(), (body or "").strip()
    text = f"{title}\n{body}"
    if (_REPOST.match(title) or _REPOST.match(body) or _BOILERPLATE.search(text)
            or NEWS_REPOST_RE.search(text) or AD_RE.search(text)):
        return False
    # 링크 또는 문장 부호만 있는 안내 글은 본문으로 세지 않는다.
    meaningful = len(re.findall(r"[가-힣A-Za-z0-9]", re.sub(r"https?://\S+", "", body)))
    return bool(media_count or meaningful >= (8 if at_risk else 24))
