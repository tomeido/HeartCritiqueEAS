"""
개인식별정보(PII) 스캐너.

주민번호, 전화번호, 이메일, 카드 및 계좌번호처럼 구조화된 식별자 패턴을 찾는다.
실명과 주소 같은 자유 형식의 정보는 검출 범위에 포함하지 않는다.
순수 표준 라이브러리만 사용.
"""

import re

# 주민등록번호/외국인등록번호: 6자리 - 성별자리(1~8) + 6자리. 하이픈 선택.
# 생년월일 6자리 뒤 성별코드(1900s 1·2, 2000s 3·4, 외국인 5~8)로 앵커링해 일반 숫자열과 구분.
RRN_RE = re.compile(r"\b\d{6}\s*-?\s*[1-8]\d{6}\b")

# 휴대폰: 010/011/016~019. 하이픈/공백 선택.
MOBILE_RE = re.compile(r"\b01[016-9][-\s.]?\d{3,4}[-\s.]?\d{4}\b")

# 유선전화: 02 또는 0XX 지역번호 + 국번 + 번호 (하이픈 필수로 오탐 억제).
LANDLINE_RE = re.compile(r"\b0(?:2|[3-6][1-5])[-\s.]\d{3,4}[-\s.]\d{4}\b")

# 이메일.
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")

# 카드번호: 4-4-4-4 (구분자 필수). 맨숫자 16자리는 LONG_DIGITS 가 별도로 잡음.
CARD_RE = re.compile(r"\b\d{4}[-\s]\d{4}[-\s]\d{4}[-\s]\d{4}\b")

# 구분자 없는 11자리 이상 연속 숫자: 계좌/카드/주민번호의 무하이픈 표기를 포괄.
# 커뮤니티 글에서 11자리 이상 '맨숫자'는 거의 식별자다(게시물 번호는 보통 더 짧음).
LONG_DIGITS_RE = re.compile(r"\b\d{11,}\b")

# 계좌 맥락 + 숫자열(은행/계좌/입금/송금 키워드 근처의 8자리 이상 하이픈 숫자).
ACCOUNT_CTX_RE = re.compile(
    r"(?:계좌|입금|송금|이체|은행|농협|국민|신한|우리|하나|기업|카카오\s*뱅크|토스)"
    r"[^\n]{0,12}?\b\d{2,6}[-\s]\d{2,6}[-\s]\d{2,7}\b"
)

_DETECTORS = (
    ("rrn", RRN_RE),
    ("mobile", MOBILE_RE),
    ("landline", LANDLINE_RE),
    ("email", EMAIL_RE),
    ("card", CARD_RE),
    ("account", ACCOUNT_CTX_RE),
    ("long_digits", LONG_DIGITS_RE),
)


def _mask(s: str) -> str:
    """샘플 로깅용 마스킹(앞 2자만 남기고 가린다 — 로그에도 원문 PII 를 남기지 않음)."""
    s = s.strip()
    if len(s) <= 2:
        return "*" * len(s)
    return s[:2] + "*" * (len(s) - 2)


# 캡처 본문은 매우 길 수 있다(전체 게시글). EMAIL_RE 등 일부 패턴은 병적 입력
# ('a.a.a…@' 류)에서 이차 백트래킹(ReDoS)을 일으켜 한 번의 search 가 수 초~수십 초를
# 잡아먹고 호출부를 정지시킬 수 있다. 고정 크기 청크로 끊어 스캔하면 각 청크가
# 상수 비용이 되어 전체가 선형(O(n))으로 묶인다. overlap 은 실제 식별자 최대 길이보다
# 크게 둬, 청크 경계에 걸친 PII 도 한 청크 안에 온전히 들어오게 한다.
_SCAN_CHUNK = 4000
_SCAN_OVERLAP = 128


def scan(text: str) -> dict:
    """본문에서 구조적 PII 를 탐지. 반환: {hit, kinds, samples}.
    samples 는 마스킹된 일부(디버깅/감사 로그용, 원문 미노출).
    병적 입력에 의한 정규식 폭주를 막기 위해 고정 크기 청크로 분할 스캔한다(선형)."""
    text = text or ""
    kinds: list[str] = []
    samples: list[str] = []
    seen: set[str] = set()
    n = len(text)
    i = 0
    while i < n:
        seg = text[i:i + _SCAN_CHUNK + _SCAN_OVERLAP]
        for kind, rx in _DETECTORS:
            if kind in seen:
                continue
            m = rx.search(seg)
            if m:
                seen.add(kind)
                kinds.append(kind)
                samples.append(f"{kind}:{_mask(m.group(0))}")
        if len(seen) == len(_DETECTORS):
            break  # 모든 종류 검출됨 — 더 볼 필요 없음
        i += _SCAN_CHUNK
    return {"hit": bool(kinds), "kinds": kinds, "samples": samples}


def has_pii(text: str) -> bool:
    """구조적 PII 검출 여부(승격 게이트용 간편 판정)."""
    return scan(text)["hit"]
