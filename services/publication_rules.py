"""로컬 관측 기록의 발행 기준. 공개 문구에는 사전 정의된 표현과 날짜만 쓴다."""

import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from services.community_sources import ARTICLE_BOARDS
from services.pii import has_pii
from services.value import AD_RE, NEWS_REPOST_RE
from services.volatility import ACCUSATION_RE

KST = timezone(timedelta(hours=9))

# 출처는 공개 시 링크가 된다. 작성자명, 임의 쿼리, 추적 매개변수 등은 허용하지 않는다.
# 뉴스·거래 게시판을 제외한 수집기의 공개 글 주소 형식만 사용한다.
# 목록의 단어만으로는 발행하지 않는다. 본문의 완료된 행동·감사·직접 경험을 확인한다.
_KINDNESS = (
    ("나눔에 대한 감사", r"(?:나눔|선물)\s*(?:해\s*)?주신.{0,36}(?:감사|고맙)|나눔\s*받(?:았|은).{0,48}(?:감사|고맙)"),
    ("어려울 때 받은 도움", (r"(?:도와\s*주신|도움을?\s*주신|구해\s*주신|살려\s*주신|챙겨\s*주셔서).{0,40}(?:감사|고맙)"
                          r"|(?:도와\s*주셨|도움을?\s*받았).{0,48}(?:감사|고맙)")),
    ("분실물을 돌려준 일", r"(?:지갑|가방|휴대폰|분실물).{0,45}(?:찾아|돌려)\s*(?:주셨|드렸|줬)"),
    ("자리 양보", r"(?:자리|좌석).{0,14}양보해?\s*(?:주셨|드렸|줬)"),
    ("응급 구조", r"(?:심폐소생술|응급처치|구조대).{0,60}(?:살렸|살려\s*주셨|구했|구해\s*주셨)"),
    ("기부와 후원", (r"(?:저는|제가|우리가|저희|직접|올해도|이번에도).{0,60}(?:기부|후원)(?:를|을)?\s*(?:했|해왔|하고\s*왔)"
                   r"|처음\s*기부한\s*곳.{0,160}기부를\s*해서")),
    ("헌혈", r"(?:제가|저는|오늘|올해|이번|번째|마지막).{0,40}헌혈(?:을)?\s*(?:했|하고\s*왔|하고\s*돌아왔|끝냈)"),
    ("봉사 활동", r"(?:저는|제가|직접|저희|오늘).{0,60}봉사\s*활동(?:을)?\s*(?:했|다녀왔|하고\s*왔)"),
)
_CRITIQUE = (
    ("임금 미지급", r"임금\s*체불|(?:월급|임금|급여|퇴직금).{0,16}(?:못\s*받|받지\s*못|밀렸|미지급)"),
    ("환불·교환 거부", r"(?:환불|교환|반품).{0,16}(?:거부|거절|받지\s*못|안\s*해\s*주)"),
    ("소비자 안전", r"(?:이물질|제품\s*결함|불량품|유통기한이?\s*지난).{0,40}(?:발견|피해|신고|나왔)"),
    ("직장 내 부당 대우", r"(?:직장|회사|상사|직속|근무).{0,32}(?:갑질|괴롭힘|폭언).{0,15}(?:당했|받았|목격|신고)"),
)
_EXPERIENCE = re.compile(r"(?<![가-힣])(?:제가|저는|저희|내가|직접)|겪었|당했|목격했|신고했|접수했|못\s*받았")
_UNCERTAIN = re.compile(
    r"가상\s*(?:사례|상황)|소설|드라마|게임\s*속|풍자|허구|펌글|퍼온\s*글|^\s*\[펌\]|"
    r"사실이\s*아니|거짓말|허위\s*사실|(?:기부|후원)\s*(?:요청|모집)|하지\s*않았|"
    r"(?:했|셨|줬|왔|렸|됐|받았)(?:다면|으면|는지|을까)|적(?:은|이)?\s*없|"
    r"(?:체불|거절|거부|갑질|괴롭힘|폭언|결함|미지급).{0,15}(?:아니|없었|않았|않습|않는|오해)"
)


class Record(NamedTuple):
    category: str
    topic: str
    board: str


def classify(row: dict) -> Record | None:
    """선행은 생존 확인 후 보충할 수 있다. 비판은 생전 원문과 HTTP 삭제 증거를 모두 요구한다."""
    body = row.get("body_text") or ""
    board = ARTICLE_BOARDS.get(row.get("source"))
    if (not board or not board[1].fullmatch(row.get("url") or "") or len(body.strip()) < 40
            or not row.get("captured_at") or row.get("selection_reason")
            or row.get("promotion_status") or row.get("promoted_story_id")
            or hashlib.sha256(body.encode()).hexdigest() != row.get("content_hash")):
        return None
    deleted = row.get("hard_deleted_at")
    if deleted:
        if row["status"] != "deleted" or row["http_code"] not in (404, 410):
            return None
    elif row["status"] != "live" or row["http_code"] != 200:
        return None
    try:
        captured_at = datetime.fromisoformat(row["captured_at"])
        if not captured_at.tzinfo or (deleted and datetime.fromisoformat(deleted) <= captured_at):
            return None
    except (ValueError, TypeError):
        return None
    text = (row.get("title") or "") + "\n" + body
    # 번호·이메일이 한글 조사와 붙어도 단어 경계가 생기도록 한 번 더 검사한다.
    if (has_pii(text) or has_pii(re.sub("[가-힣]+", " ", text))
            or any(rule.search(text) for rule in (AD_RE, NEWS_REPOST_RE, _UNCERTAIN))):
        return None
    kind = next((topic for topic, rule in _KINDNESS if re.search(rule, body)), None)
    harm = next((topic for topic, rule in _CRITIQUE if re.search(rule, body)), None)
    if kind and not harm and not ACCUSATION_RE.search(text):
        return Record("kindness", kind, board[0])
    if deleted and harm and not kind and _EXPERIENCE.search(body):
        return Record("critique", harm, board[0])
    return None


def _date(stamp: str) -> str:
    return datetime.fromisoformat(stamp).astimezone(KST).strftime("%Y년 %m월 %d일")


def render(record: Record, row: dict, checked_at: datetime) -> tuple[str, str]:
    """원제목, 본문 발췌, 작성자, 임의의 출처 문자열은 공개 필드에 넣지 않는다."""
    title = f"{record.board} · {record.topic}"
    if record.category == "kindness":
        intro = {
            "나눔에 대한 감사": "나눔을 받은 글쓴이가 선물을 건넨 사람에게 감사를 전했습니다.",
            "어려울 때 받은 도움": "글쓴이는 어려울 때 도움을 준 사람에게 감사를 전했습니다.",
            "분실물을 돌려준 일": "잃어버린 물건을 찾아 돌려준 사연이 올라왔습니다.",
            "자리 양보": "다른 사람에게 자리를 양보한 일을 담은 글입니다.",
            "응급 구조": "위급한 순간에 사람을 구한 일을 담은 글입니다.",
            "기부와 후원": "글쓴이가 기부나 후원에 참여한 경험을 나눴습니다.",
            "헌혈": "헌혈을 마친 글쓴이가 자신의 경험을 나눴습니다.",
            "봉사 활동": "글쓴이가 봉사 활동에 참여한 경험을 나눴습니다.",
        }[record.topic]
    else:
        intro = f"‘{record.topic}’에 관해 글쓴이가 제기한 문제입니다. 주장의 사실 여부는 확인되지 않았습니다."
    observed = f"{_date(row['captured_at'])}에 {record.board}에서 원문을 확인했습니다."
    if row.get("hard_deleted_at"):
        status = (f"{_date(row['hard_deleted_at'])}에 같은 주소에서 HTTP {row['http_code']} 응답을 받았습니다. "
                  "글이 보이지 않는 이유는 알 수 없습니다.")
    elif _date(row["captured_at"]) == _date(checked_at.isoformat()):
        status = "발행 직전 다시 확인했을 때도 같은 글이 열렸습니다."
    else:
        status = f"{_date(checked_at.isoformat())} 발행 직전에도 같은 글이 열렸습니다."
    return f"{intro}\n\n{observed} {status}", title
