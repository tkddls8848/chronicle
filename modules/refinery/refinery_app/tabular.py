"""원본 파일을 헤더와 행으로 읽는다. 행은 두 번 훑는다(타입 판별, 변환).

인코딩 판별은 crawler `profiling/schema_infer.py`와 겹치지만 가져다 쓰지 않는다. 그쪽은 표본의
첫 부분을 너그럽게 읽고, 이쪽은 파일 전체를 엄격하게 읽어 깨진 글자를 정상 값으로 남기지 않는다.
"""

from __future__ import annotations

import codecs
import csv
import itertools
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from .types import is_missing

csv.field_size_limit(1 << 24)
ENCODINGS = ("utf-8-sig", "cp949")
DELIMITERS = ",\t|;"
SNIFF_LINES = 50


class TableError(ValueError):
    """표로 읽을 수 없는 원본."""


@dataclass(frozen=True)
class RawTable:
    header: list[str]
    rows: Callable[[], Iterator[list[Any]]]
    header_row: int
    sheet: str | None = None
    encoding: str | None = None
    delimiter: str | None = None
    pad_short_rows: bool = False

    @property
    def width(self) -> int:
        return len(self.header)


def detect_encoding(path: Path) -> str:
    """파일 전체를 엄격하게 디코딩해 본다. 큰 파일도 증분 디코더로 조각마다 확인한다."""
    for encoding in ENCODINGS:
        decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    decoder.decode(chunk)
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            continue
        return encoding
    raise TableError("인코딩을 판별하지 못했습니다(utf-8·cp949가 아님).")


def detect_delimiter(path: Path, encoding: str, fmt: str) -> str:
    if fmt == "tsv":
        return "\t"
    with path.open(encoding=encoding, newline="") as handle:
        sample = "".join(itertools.islice(handle, SNIFF_LINES))
    try:
        return csv.Sniffer().sniff(sample, delimiters=DELIMITERS).delimiter
    except csv.Error:
        return ","


def clean_header(raw: list[Any]) -> list[str]:
    """BOM·앞뒤 공백을 지우고, 빈 이름은 `컬럼_{순번}`, 중복은 뒤에 `_2`·`_3`을 붙인다.

    중복은 대소문자를 가리지 않고 센다. DuckDB는 따옴표로 감싼 이름도 대소문자를 가리지 않아
    `ID`·`id`를 두 컬럼으로 두면 한쪽 값이 사라진다.
    """
    names: list[str] = []
    used: set[str] = set()
    for index, value in enumerate(raw, start=1):
        base = ("" if value is None else str(value)).replace("\ufeff", "").strip() or f"컬럼_{index}"
        name, count = base, 1
        while name.casefold() in used:
            count += 1
            name = f"{base}_{count}"
        used.add(name.casefold())
        names.append(name)
    return names


def is_blank(row: list[Any] | tuple[Any, ...]) -> bool:
    return all(is_missing(cell) for cell in row)


def trim_header(raw: list[Any]) -> list[Any]:
    """오른쪽 끝의 빈 헤더 칸(행 끝 구분자)을 뗀다."""
    header = list(raw)
    while header and is_missing(header[-1]):
        header.pop()
    return header


def fit_row(row: list[Any] | tuple[Any, ...], width: int, pad: bool = False) -> list[Any] | None:
    """헤더 폭에 맞춘다. 오른쪽 빈 칸은 무시하고, 칸 수가 다르면 None(뺄 행)."""
    cells = list(row)
    if len(cells) > width and is_blank(cells[width:]):
        cells = cells[:width]
    if len(cells) < width and pad:
        cells += [None] * (width - len(cells))
    return cells if len(cells) == width else None


def read_delimited(path: Path, fmt: str) -> RawTable:
    encoding = detect_encoding(path)
    delimiter = detect_delimiter(path, encoding, fmt)
    with path.open(encoding=encoding, newline="") as handle:
        header_raw = trim_header(next(csv.reader(handle, delimiter=delimiter), []))
    if not header_raw:
        raise TableError("헤더 행이 없습니다.")

    def rows() -> Iterator[list[Any]]:
        with path.open(encoding=encoding, newline="") as handle:
            reader = csv.reader(handle, delimiter=delimiter)
            next(reader, None)
            for row in reader:
                if not is_blank(row):
                    yield row

    return RawTable(clean_header(header_raw), rows, 1, None, encoding, delimiter)


HEADER_SCAN_ROWS = 20


def read_xlsx(path: Path) -> tuple[list[tuple[int, RawTable]], list[str]]:
    """시트마다 표 하나. 헤더는 처음 20행 중 비어 있지 않은 칸이 가장 넓은 폭의 절반 이상(최소 2)인 첫 행.

    공문서 xlsx는 맨 위에 제목·작성 기관 행이 흔하다. 숨긴 시트도 읽는다. 수식은 저장된 결과값을
    쓰고(data_only), 결과값이 없으면 빈 칸이다.
    """
    import openpyxl

    try:
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - 깨진 xlsx는 표가 아니다
        raise TableError(f"xlsx를 열지 못했습니다: {exc}") from exc
    tables: list[tuple[int, RawTable]] = []
    notes: list[str] = []
    try:
        for index, sheet in enumerate(book.worksheets, start=1):
            # read_only 모드는 시트의 <dimension>을 믿는데, 이 값을 틀리게 쓰는 내보내기 도구가 있다.
            sheet.reset_dimensions()
            head = [list(row) for row in itertools.islice(sheet.iter_rows(values_only=True), HEADER_SCAN_ROWS)]
            counts = [sum(not is_missing(cell) for cell in row) for row in head]
            threshold = max(2, (max(counts, default=0) + 1) // 2)
            found = next((i for i, count in enumerate(counts) if count >= threshold), None)
            if found is None:
                notes.append(f"{sheet.title}: 헤더 행을 찾지 못해 건너뜀")
                continue
            header = clean_header(trim_header(head[found]))
            tables.append((index, RawTable(header, _sheet_rows(path, index, found + 1), found + 1, sheet.title, pad_short_rows=True)))
    finally:
        book.close()
    return tables, notes


def _sheet_rows(path: Path, index: int, header_row: int) -> Callable[[], Iterator[list[Any]]]:
    def rows() -> Iterator[list[Any]]:
        import openpyxl

        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = book.worksheets[index - 1]
            sheet.reset_dimensions()
            for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
                if not is_blank(row):
                    yield list(row)
        finally:
            book.close()

    return rows
