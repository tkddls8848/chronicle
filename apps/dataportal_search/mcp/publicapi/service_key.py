"""서비스키 해석과 로그 가림.

사용자가 자기 설정 폴더에 저장한 키(``python -m dataportal_search.mcp.key set``)를 쓴다. 저장소
서비스키는 `.env`나 프로세스 환경변수에서 읽지 않는다. 기관키는 config의 호스트·인자 허용 표에 한해
보호 저장소 다음으로 환경변수·루트 `.env`를 읽는다. 포털이 인코딩해 배포한 키를 정확히 한 번 디코드해 돌려주므로 반환값은 사람이
읽는 원본 키이고, 쿼리 문자열로 나갈 때 한 번만 인코딩된다.

같은 규칙이 다른 서비스에도 따로 있을 수 있다. 서비스끼리 import하지 않으므로 여기에 따로 둔다. 의도한 복제다.

미설정이면 ``None``이다. 조회기는 키가 필요한 연산에 이르러서야 판단한다.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import quote, unquote

from ...config import read_service_key, read_agency_key
from .spec import is_key_param, is_agency_key_param

__all__ = ["resolve_service_key"]


_QUERY_PAIR = re.compile(r'([?&])([^=&\s"#]+)=([^&\s"#]*)')
_RESPONSE_URL = re.compile(
    r'(?:https?://|//|\.{0,2}/|[\w.~-]+\?|(?<![\w#])\?)[^\s<>"\'\\]+'
    r'|(?:https?%3a%2f%2f|(?:\.\.?|%2e%2e)?%2f|[\w.~-]+%3f|(?<![\w#])%3f)[^\s<>"\'\\]+', re.IGNORECASE)
_RESPONSE_PAIR = re.compile(r'([?&](?:amp;|#38;|#x26;)?)([^=&\s"\'<>#]+)=([^&\s"\'<>#]*)', re.IGNORECASE)
_JSON_ESCAPE = re.compile(r'\\u([0-9a-f]{4})', re.IGNORECASE)
_URL_FRAGMENT = re.compile(r'#(?![0-9]+;|x[0-9a-f]+;)', re.IGNORECASE)


def redact_response_urls(value, *, count_masked: bool = False):
    """응답 값의 URL만 검사한다. 비인증 인자와 일반 key/value 업무 데이터는 보존한다."""
    count = 0

    def url_value(match):
        nonlocal count
        original = match.group(0)
        encoded = bool(re.search(r'%3f', original, re.IGNORECASE)) and '?' not in original
        url = unquote(original) if encoded else original
        def key_name(name):
            name = unquote(name)
            # 응답 링크의 인증값은 전송 키 선택이나 수신 호스트와 무관하게 가린다.
            return is_key_param(name) or is_agency_key_param(name)

        def pair_value(pair):
            nonlocal count
            name, secret = pair.group(2), pair.group(3)
            if secret == "***":
                if count_masked and key_name(name):
                    count += 1
                return pair.group(0)
            if secret and secret != "[redacted]" and key_name(name):
                count += 1
                return f"{pair.group(1)}{name}=[redacted]"
            return pair.group(0)

        fragment = _URL_FRAGMENT.search(url)
        end = fragment.start() if fragment else len(url)
        path, separator, query = url[:end].partition("?")
        safe = path + (_RESPONSE_PAIR.sub(pair_value, separator + query) if separator else "") + url[end:]
        if encoded:
            return quote(safe, safe="") if safe != url else original
        return safe

    def walk(node):
        if isinstance(node, str):
            before = count
            decoded = _JSON_ESCAPE.sub(lambda match: chr(int(match.group(1), 16)), node.replace(r'\/', '/'))
            safe = _RESPONSE_URL.sub(url_value, decoded)
            return safe if count > before else node
        if isinstance(node, dict):
            return {key: walk(item) for key, item in node.items()}
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    safe = walk(value)
    return safe, count


def _redact_pair(match: re.Match) -> str:
    name = match.group(2)
    # 키 자리 이름(serviceKey·crtfcKey·apiKey 등)이면 값을 가린다. 이름 판정은 spec과 같다.
    if is_key_param(unquote(name)):
        return f"{match.group(1)}{name}=[redacted]"
    return match.group(0)


class RedactKey(logging.Filter):
    """httpx가 남기는 요청 줄에서 키 자리 인자의 값을 가린다. 인자 이름이 무엇이든 같다."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        record.msg = _QUERY_PAIR.sub(_redact_pair, message)
        record.args = ()
        return True


logging.getLogger("httpx").addFilter(RedactKey())


def resolve_service_key() -> str | None:
    """저장된 data.go.kr 서비스키. 저장한 적이 없으면 ``None``."""
    stored = read_service_key()
    return unquote(stored) if stored else None


def resolve_agency_key(host: str, parameter: str) -> str | None:
    """local 조회기가 명시적으로 요청한 호스트·인자의 키만 읽는다."""
    value = read_agency_key(host, parameter)
    return value or None
