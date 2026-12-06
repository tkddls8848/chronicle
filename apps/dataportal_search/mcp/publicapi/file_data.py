"""파일데이터의 형식·인코딩 판별과 CSV 셀 정리."""

from __future__ import annotations

import csv
import html
import io
import json
import re
from typing import Any


# 파일데이터 앞 바이트로 표로 읽지 못하는 형식을 가린다. CSV로 읽으면 깨진 행을 정상처럼 낸다.
_FILE_SIGNATURES = (
    (b"\x89PNG", "PNG 이미지"), (b"\xff\xd8\xff", "JPEG 이미지"), (b"GIF8", "GIF 이미지"), (b"%PDF", "PDF"),
    (b"\xd0\xcf\x11\xe0", "OLE(hwp·xls·doc)"), (b"HWP Document File", "HWP"),
)
# 파일 인코딩을 판별하지 못해도 바꾼 글자가 이 비율 이하면 읽고 그 수를 알린다.
MAX_DECODE_ERROR_RATIO = 0.001
# 엑셀이 셀에 남긴 OOXML 제어 문자 표기(_x000D_는 \r).
_OOXML_ESCAPE = re.compile(r"_x00([01][0-9A-Fa-f])_")


def _large_integer(text: str) -> bool:
    """double 안전 범위를 넘는 정수 표기. 긴 값도 수로 바꾸지 않고 판정한다."""
    digits = text.removeprefix("-")
    if not digits.isascii() or not digits.isdigit():
        return False
    digits = digits.lstrip("0")
    bound = "9007199254740991"
    return len(digits) > len(bound) or len(digits) == len(bound) and digits > bound


def _json_integer(text: str) -> int | str:
    # JSON을 double로 읽는 클라이언트에서도 원래 자릿수를 보존한다.
    return text if _large_integer(text) else int(text)


def _file_format(head: bytes) -> str | None:
    """표로 읽지 못하는 파일 형식 이름. CSV·JSON·XML이면 None이다."""
    if head.startswith(b"PK\x03\x04"):
        # OOXML·HWPX도 ZIP이다. 앞쪽 항목 이름으로 가린다.
        if b"ppt/" in head:
            return "PPTX"
        return "xlsx" if b"xl/" in head or b"[Content_Types].xml" in head else "HWPX" if b"hwp" in head else "zip"
    if head.startswith(b"BM") and head[6:10] == b"\0\0\0\0":
        return "BMP 이미지"
    if head[4:8] == b"ftyp":
        return "MP4 동영상"
    return next((name for magic, name in _FILE_SIGNATURES if head.startswith(magic)), None)


def _decode_file(body: bytes) -> tuple[str | None, int]:
    """파일 전체를 utf-8-sig, cp949 순으로 엄격하게 읽는다. (본문, 바꾼 글자 수)를 돌려준다.

    refinery처럼 깨진 글자를 값으로 내지 않는다. 둘 다 실패하면 바꾼 글자가 적은 쪽으로 읽되(cp949 본문을
    utf-8로 읽으면 대부분이 깨진다) 그 비율이 ``MAX_DECODE_ERROR_RATIO`` 이하일 때만 쓰고, 넘으면 None이다.
    euc-kr은 cp949의 부분집합이라 따로 보지 않는다.
    """
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return body.decode(encoding), 0
        except UnicodeDecodeError:
            continue
    text = min((body.decode(encoding, errors="replace") for encoding in ("cp949", "utf-8-sig")),
               key=lambda decoded: decoded.count("\ufffd"))
    errors = text.count("\ufffd")
    return (text, errors) if errors <= MAX_DECODE_ERROR_RATIO * len(text) else (None, errors)


def _clean_cell(text: str, *, entities: bool = True) -> str:
    """엑셀에서 옮긴 셀의 표기를 걷어낸다: ``_x000D_`` 같은 OOXML 표기, U+00AD, 맨 앞 문자열 표시 ``'``.

    ``'20240101``처럼 남으면 앞부분 일치(``20*``)가 0건이 된다. 따옴표로 감싼 값('가')은 그대로 둔다.
    """
    if entities:
        text = html.unescape(text)
    text = _OOXML_ESCAPE.sub(lambda found: chr(int(found.group(1), 16)), text).replace("\u00ad", "")
    return text[1:] if text.startswith("'") and not text.endswith("'") else text


def _clean_file_cells(value: Any, *, entities: bool = True) -> Any:
    if isinstance(value, dict):
        return {_clean_cell(str(key), entities=False): _clean_file_cells(item, entities=entities) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean_file_cells(item, entities=entities) for item in value]
    return _clean_cell(value, entities=entities) if isinstance(value, str) else value


def _drop_partial_csv_line(body: bytes) -> bytes:
    last_newline = max(body.rfind(b"\n"), body.rfind(b"\r"))
    return body[: last_newline + 1] if last_newline >= 0 else b""


def _file_records(text: str, kind: str) -> Any:
    """JSON으로 시작하는 파일은 JSON으로, 나머지는 CSV로 읽는다. 한 열짜리 깨진 행을 만들지 않는다."""
    if kind == "json":
        try:
            return json.loads(text, strict=False, parse_int=_json_integer)
        except ValueError:
            pass  # 대괄호로 시작하는 CSV 머리글("[구분],값")이다.
    return [
        {str(key): "" if value is None else value for key, value in row.items() if key is not None}
        for row in csv.DictReader(io.StringIO(text, newline=""))
    ]
