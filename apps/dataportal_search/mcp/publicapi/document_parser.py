"""격리된 문서 파서. 입력 바이트만 읽고 링크·관계·매크로·첨부는 실행하지 않는다.

별도 Python 프로세스에서 실행하여 호출 쪽이 시간 상한에서 종료할 수 있다.
ZIP/XML/CFB는 표준 라이브러리, PDF 글 층만 pypdf를 쓴다.
"""
from __future__ import annotations

import io
import json
import logging
import posixpath
import re
import struct
import sys
import zipfile
from datetime import datetime, timedelta
import math
from xml.etree import ElementTree as ET
from xml.parsers import expat


OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class Rejected(Exception):
    pass


def _xml(raw, depth_limit):
    # Expat의 선언 콜백은 UTF-16 등 인코딩과 관계없이 내부·외부 엔티티를 거절한다.
    parser = expat.ParserCreate(namespace_separator="}")
    builder = ET.TreeBuilder()
    depth = 0

    def start(name, attrs):
        nonlocal depth
        depth += 1
        if depth > depth_limit:
            raise Rejected("depth_limit")
        builder.start(name, attrs)

    def end(name):
        nonlocal depth
        builder.end(name)
        depth -= 1

    def forbidden(*_):
        raise Rejected("xml_declaration")

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = builder.data
    parser.StartDoctypeDeclHandler = forbidden
    parser.EntityDeclHandler = forbidden
    parser.ExternalEntityRefHandler = forbidden
    parser.Parse(raw, True)
    return builder.close()


def _local(element):
    return element.tag.rsplit("}", 1)[-1]


def _body_text(root, char_limit, *, flatten_cells=False):
    """본문 text 요소만 읽고 문단·행·셀 경계를 남긴다. 속성·관계 URL은 읽지 않는다."""
    out = []
    size = 0

    def emit(text):
        nonlocal size
        size += len(text)
        if size > char_limit:
            raise Rejected("text_limit")
        out.append(text)

    def walk(node):
        name = _local(node)
        if name in {"script", "Scripts", "BinaryData", "object", "object-ole", "fieldBegin", "fieldEnd", "shapeComment"}:
            return
        if name == "t":
            emit("".join(node.itertext()))
            return
        if flatten_cells and name == "tc":
            emit(_body_text(node, char_limit - size).replace("\n", " "))
            emit("\t")
            return
        # ODT의 본문은 p/h/span/a 등 요소에 직접 들어 있다. DOCX/HWPX의 p 안에는 공백만 있다.
        if node.text and node.text.strip():
            emit(node.text)
        if name in {"br", "line-break"}:
            emit("\n")
        elif name == "tab":
            emit("\t")
        elif name == "s":
            emit(" ")
        for child in node:
            walk(child)
            if child.tail and child.tail.strip():
                emit(child.tail)
        if name in {"tc", "table-cell", "covered-table-cell"}:
            emit("\t")
        elif name in {"p", "h", "tr", "table-row"}:
            emit("\n")

    walk(root)
    # 셀 안의 문단은 셀 사이 탭과 함께 한 줄로 편다.
    text = "".join(out)
    text = re.sub(r"\n+\t", "\t", text)
    return "\n".join(line.strip("\t \r") for line in text.splitlines() if line.strip())


def _zip(data, limits):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > limits["max_document_entries"]:
            raise Rejected("entries_limit")
        if any(info.flag_bits & 1 for info in entries):
            raise Rejected("encrypted")
        if sum(info.file_size for info in entries) > limits["max_document_unpacked_bytes"]:
            raise Rejected("unpacked_limit")
        names = {info.filename for info in entries}
        if len(names) != len(entries):
            raise Rejected("invalid_document")
        for name in names:
            parts = name.replace("\\", "/").split("/")
            if len(parts) > limits["max_document_depth"] or ".." in parts or name.startswith(("/", "\\")):
                raise Rejected("depth_limit")
        if "xl/workbook.xml" in names:
            return _xlsx(archive, names, limits)
        slides = sorted((name for name in names if re.fullmatch(r"ppt/slides/slide[1-9]\d*\.xml", name)),
                        key=lambda name: int(re.search(r"slide(\d+)\.xml$", name)[1]))
        if slides:
            return _pptx(archive, names, slides, limits)
        if "word/document.xml" in names:
            kind, bodies = "docx", ["word/document.xml"]
        elif "content.xml" in names and "mimetype" in names:
            if archive.read("mimetype") != b"application/vnd.oasis.opendocument.text":
                raise Rejected("unsupported_zip")
            kind, bodies = "odt", ["content.xml"]
            if "META-INF/manifest.xml" in names:
                manifest = _xml(archive.read("META-INF/manifest.xml"), limits["max_document_depth"])
                if any(_local(node) == "encryption-data" for node in manifest.iter()):
                    raise Rejected("encrypted")
        else:
            bodies = sorted((name for name in names if re.fullmatch(r"Contents/section\d+\.xml", name)),
                            key=lambda name: int(re.search(r"\d+", name).group()))
            if not bodies:
                raise Rejected("unsupported_zip")
            kind = "hwpx"
        pages = []
        chars = 0
        for name in bodies:
            raw = archive.read(name)
            root = _xml(raw, limits["max_document_depth"])
            if kind in {"docx", "odt"}:
                body = next((node for node in root.iter() if _local(node) == "body"), None)
                root = body if body is not None else root
            text = _body_text(root, limits["max_document_chars"] - chars)
            chars += len(text) + 2
            if chars > limits["max_document_chars"]:
                raise Rejected("text_limit")
            pages.append(text)
        return {"format": kind, "pages": pages}


def _pptx(archive, names, slides, limits):
    """슬라이드 글층과 내부 관계로 연결된 노트만 숫자 순서로 읽는다."""
    if len(slides) > limits["max_document_pages"]:
        raise Rejected("pages_limit")
    pages, chars = [], 0

    def text(name):
        root = _xml(archive.read(name), limits["max_document_depth"])
        return _body_text(root, limits["max_document_chars"] - chars, flatten_cells=True)

    for name in slides:
        page = text(name)
        chars += len(page) + 16
        relation = "ppt/slides/_rels/" + posixpath.basename(name) + ".rels"
        if relation in names:
            root = _xml(archive.read(relation), limits["max_document_depth"])
            for node in root:
                if (_local(node) != "Relationship" or node.get("TargetMode") == "External"
                        or node.get("Type", "").rsplit("/", 1)[-1] != "notesSlide"):
                    continue
                target = node.get("Target", "")
                path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else "ppt/slides/" + target)
                # 압축 내부의 노트 본문만 읽는다. 외부 URL·임베드는 따르지 않는다.
                if path in names and re.fullmatch(r"ppt/notesSlides/notesSlide[1-9]\d*\.xml", path):
                    note = text(path)
                    if note:
                        page += "\n[노트]\n" + note
                        chars += len(note) + 6
        if chars > limits["max_document_chars"]:
            raise Rejected("text_limit")
        pages.append(page)
    return {"format": "pptx", "pages": pages, "page_numbers": True, "total_pages": len(pages)}


def _xlsx_date_kind(number, code):
    if number in {18, 19, 20, 21, 32, 33, 45, 46, 47, 55, 56}:
        return False, True
    if number == 22:
        return True, True
    if number in {*range(14, 18), *range(27, 37), *range(50, 59)}:
        return True, False
    # 리터럴·색상·조건·로캘과 이스케이프 문자는 토큰으로 세지 않는다.
    code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.|_.|\*.', "", code).lower()
    clock = bool(re.search(r"[hs]", code))
    date = bool(re.search(r"[yd]", code)) or ("m" in code and not clock)
    return date, clock


def _xlsx_date(value, kind, date1904):
    if not any(kind):
        return value
    try:
        serial = float(value)
        if not math.isfinite(serial) or serial < 0:
            return value
        # Excel의 1900년 가상 윤일 이전은 하루를 보정한다.
        days = serial + (not date1904 and 0 < serial < 60)
        stamp = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
        stamp += timedelta(seconds=round(days * 86400))
        date, clock = kind
        if date and clock:
            return stamp.isoformat(sep=" ", timespec="seconds")
        return stamp.date().isoformat() if date else stamp.time().isoformat(timespec="seconds")
    except (ValueError, OverflowError):
        return value


def _xlsx(archive, names, limits):
    """저장된 셀 값을 행으로 읽고 날짜 서식의 숫자만 ISO로 바꾼다."""
    def xml(name):
        return _xml(archive.read(name), limits["max_document_depth"])

    def cell_text(node):
        if _local(node) == "rPh":
            return ""
        if _local(node) == "t":
            return node.text or ""
        return "".join(cell_text(child) for child in node)

    workbook = xml("xl/workbook.xml")
    date1904 = any(_local(node) == "workbookPr" and node.get("date1904", "").lower() in {"1", "true"}
                   for node in workbook)
    formats = []
    if "xl/styles.xml" in names:
        try:
            styles = xml("xl/styles.xml")
            if _local(styles) == "styleSheet":
                custom = {int(node.get("numFmtId")): node.get("formatCode", "")
                          for group in styles if _local(group) == "numFmts"
                          for node in group if _local(node) == "numFmt"}
                formats = [_xlsx_date_kind(int(node.get("numFmtId")), custom.get(int(node.get("numFmtId")), ""))
                           for group in styles if _local(group) == "cellXfs"
                           for node in group if _local(node) == "xf"]
        except (ValueError, TypeError, expat.ExpatError):
            # 선택적인 서식 정보만 망가졌으면 저장값으로 읽는다. 안전 상한 위반은 위로 전달한다.
            formats = []
    strings = []
    if "xl/sharedStrings.xml" in names:
        strings = [cell_text(node) for node in xml("xl/sharedStrings.xml") if _local(node) == "si"]
    relations = {}
    for node in xml("xl/_rels/workbook.xml.rels"):
        if _local(node) != "Relationship":
            continue
        target = node.get("Target", "")
        if node.get("TargetMode") == "External":
            continue
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else "xl/" + target)
        # 압축 안의 시트 본문만 연다. 외부 링크·임베드는 읽지 않는다.
        if path in names and path.startswith("xl/worksheets/") and path.endswith(".xml"):
            relations[node.get("Id")] = path
    pages, chars = [], 0
    for sheet in workbook.iter():
        if _local(sheet) != "sheet":
            continue
        relation = next((value for key, value in sheet.attrib.items() if key.rsplit("}", 1)[-1] == "id"), None)
        if relation not in relations:
            raise Rejected("invalid_document")
        parts = []

        def emit(value):
            nonlocal chars
            chars += len(value)
            if chars > limits["max_document_chars"]:
                raise Rejected("text_limit")
            parts.append(value)

        emit(f"[시트: {sheet.get('name', '')}]\n")
        last_row = 0
        for row in xml(relations[relation]).iter():
            if _local(row) != "row":
                continue
            number = int(row.get("r", last_row + 1))
            if not last_row < number <= 1048576:
                raise Rejected("invalid_document")
            emit("\n" * (number - last_row - 1))
            last_row, column = number, 0
            for cell in row:
                if _local(cell) != "c":
                    continue
                ref = cell.get("r", "")
                index = column + 1
                if ref:
                    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", ref)
                    if not match or int(match[2]) != number:
                        raise Rejected("invalid_document")
                    index = 0
                    for letter in match[1]:
                        index = index * 26 + ord(letter) - ord("A") + 1
                if not column < index <= 16384:
                    raise Rejected("invalid_document")
                emit("\t" * (index - column - (not column)))
                column = index
                value = next((node.text or "" for node in cell if _local(node) == "v"), "")
                if cell.get("t") == "s" and value:
                    offset = int(value)
                    if not 0 <= offset < len(strings):
                        raise Rejected("invalid_document")
                    value = strings[offset]
                elif cell.get("t") == "inlineStr":
                    value = cell_text(cell)
                elif cell.get("t", "n") == "n":
                    try:
                        style = int(cell.get("s", "0"))
                    except ValueError:
                        style = -1
                    if 0 <= style < len(formats):
                        value = _xlsx_date(value, formats[style], date1904)
                emit(value)
            emit("\n")
        # 마지막 행 경계는 문서 조각 사이의 두 줄이 맡는다.
        text = "".join(parts)
        text = "\n".join(line.rstrip("\t") for line in text.split("\n"))
        if last_row:
            text = text[:-1]
        # 문서 조각 사이의 두 줄도 기존 글자 상한에 포함한다.
        emit("\n" if last_row else "\n\n")
        pages.append(text)
    return {"format": "xlsx", "pages": pages}


def _pdf(data, limits):
    from pypdf import PdfReader, apply_configuration
    from pypdf.errors import LimitReachedError

    logging.getLogger("pypdf").disabled = True
    cap = limits["max_document_unpacked_bytes"]
    try:
        # 공개 설정 API로 압축 필터·누적 디코딩 작업을 제한한다. 외부 JBIG2 실행기도 쓰지 않는다.
        with apply_configuration(maximum_declared_stream_length=cap, array_based_stream_maximum_output_length=cap,
                                 zlib_maximum_output_length=cap, lzw_maximum_output_length=cap,
                                 run_length_maximum_output_length=cap, brotli_maximum_output_length=cap,
                                 jbig2_maximum_output_length=cap, jbig2dec_binary=None,
                                 image_maximum_buffer_size=cap, stream_decoding_work_maximum_length=cap,
                                 page_tree_maximum_depth=limits["max_document_depth"]):
            reader = PdfReader(io.BytesIO(data), strict=False)
            if reader.is_encrypted:
                raise Rejected("encrypted")
            if len(reader.pages) > limits["max_document_pages"]:
                raise Rejected("pages_limit")
            total = len(reader.pages)
            first, last = limits.get('page_start', 1), limits.get('page_end', total)
            if not 1 <= first <= last <= total:
                return {'format': 'pdf', 'error': 'page_range', 'total_pages': total}
            pages, chars, unpacked = [], 0, 0
            for index in range(first - 1, last):
                page = reader.pages[index]
                content = page.get_contents()
                unpacked += len(content.get_data()) if content is not None else 0
                if unpacked > cap:
                    raise Rejected("unpacked_limit")
                text = page.extract_text() or ""
                chars += len(text) + 16
                if chars > limits["max_document_chars"]:
                    raise Rejected("text_limit")
                pages.append(text)
            return {"format": "pdf", "pages": pages, "page_numbers": True,
                    "total_pages": total, "page_start": first, "page_end": last}
    except LimitReachedError as exc:
        raise Rejected("unpacked_limit") from exc


def _hwp_preview(data, limits):
    """CFB 헤더 안 DIFAT로 읽히는 HWP 5의 루트 PrvText만. 본문 레코드는 해석하지 않는다."""
    def u32(raw, offset):
        return struct.unpack_from("<I", raw, offset)[0]

    if len(data) < 512 or data[28:30] != b"\xfe\xff":
        raise Rejected("invalid_document")
    shift, mini_shift = struct.unpack_from("<HH", data, 30)
    if shift not in (9, 12) or mini_shift != 6 or u32(data, 72):
        raise Rejected("unsupported_ole")
    sector_size = 1 << shift

    def sector(index):
        start = (index + 1) * sector_size
        if index >= 0xFFFFFFFA or start + sector_size > len(data):
            raise Rejected("invalid_document")
        return data[start:start + sector_size]

    fat_ids = struct.unpack_from("<109I", data, 76)[:u32(data, 44)]
    if not fat_ids or any(index >= 0xFFFFFFFA for index in fat_ids):
        raise Rejected("invalid_document")
    fat = []
    for index in fat_ids:
        fat.extend(struct.unpack(f"<{sector_size // 4}I", sector(index)))

    def chain(first, table, read, cap):
        chunks, visited = [], set()
        index = first
        while index != 0xFFFFFFFE:
            if index in visited or index >= len(table) or len(visited) * cap[1] >= cap[0]:
                raise Rejected("invalid_document")
            visited.add(index)
            chunks.append(read(index))
            index = table[index]
        return b"".join(chunks)

    cap = limits["max_document_unpacked_bytes"]
    directory = chain(u32(data, 48), fat, sector, (min(cap, 128 * limits["max_document_entries"]), sector_size))
    entries = [directory[offset:offset + 128] for offset in range(0, len(directory), 128)]
    root = entries[0]
    names, pending, seen = {}, [u32(root, 76)], set()
    while pending:
        index = pending.pop()
        if index == 0xFFFFFFFF:
            continue
        if index in seen or index >= len(entries):
            raise Rejected("invalid_document")
        seen.add(index)
        entry = entries[index]
        length = struct.unpack_from("<H", entry, 64)[0]
        if length < 2 or length > 64 or length % 2:
            raise Rejected("invalid_document")
        name = entry[:length - 2].decode("utf-16-le")
        if entry[66] == 2:
            names[name] = entry
        pending.extend((u32(entry, 68), u32(entry, 72)))
    if "EncryptedPackage" in names or "EncryptionInfo" in names:
        raise Rejected("encrypted")
    if "FileHeader" not in names:
        raise Rejected("unsupported_ole")
    mini_fat_raw = chain(u32(data, 60), fat, sector, (cap, sector_size))
    mini_fat = struct.unpack(f"<{len(mini_fat_raw) // 4}I", mini_fat_raw)
    mini_stream = chain(u32(root, 116), fat, sector, (cap, sector_size))

    def stream(entry):
        size = struct.unpack_from("<Q", entry, 120)[0]
        if size > cap:
            raise Rejected("unpacked_limit")
        start = u32(entry, 116)
        if size >= u32(data, 56):
            raw = chain(start, fat, sector, (cap, sector_size))
        else:
            def mini(index):
                offset = index * 64
                if offset + 64 > len(mini_stream):
                    raise Rejected("invalid_document")
                return mini_stream[offset:offset + 64]
            raw = chain(start, mini_fat, mini, (cap, 64))
        if len(raw) < size:
            raise Rejected("invalid_document")
        return raw[:size]

    header = stream(names["FileHeader"])
    if not header.startswith(b"HWP Document File\x00") or len(header) < 40:
        raise Rejected("unsupported_ole")
    if u32(header, 36) & 2:
        raise Rejected("encrypted")
    if u32(header, 36) & 4:
        raise Rejected("protected")
    if "PrvText" not in names:
        raise Rejected("unsupported_ole")
    text = stream(names["PrvText"]).decode("utf-16-le").rstrip("\x00")
    if len(text) > limits["max_document_chars"]:
        raise Rejected("text_limit")
    return {"format": "hwp", "pages": [text], "partial": True, "source": "PrvText"}


def _xls(data, limits):
    import xlrd

    book = xlrd.open_workbook(file_contents=data, on_demand=True, ragged_rows=True, logfile=io.StringIO())
    pages, chars = [], 0
    try:
        if book.nsheets > limits["max_document_entries"]:
            raise Rejected("entries_limit")
        for index in range(book.nsheets):
            sheet = book.sheet_by_index(index)
            parts = [f"[시트: {sheet.name}]\n"]
            for row in range(sheet.nrows):
                values = []
                for cell in sheet.row(row):
                    value = cell.value
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(value, book.datemode).isoformat(sep=" ")
                    elif cell.ctype == xlrd.XL_CELL_NUMBER and float(value).is_integer():
                        value = int(value)
                    values.append(str(value))
                line = "\t".join(values) + "\n"
                chars += len(line)
                if chars > limits["max_document_chars"]:
                    raise Rejected("text_limit")
                parts.append(line)
            pages.append("".join(parts))
            book.unload_sheet(index)
        return {"format": "xls", "pages": pages}
    finally:
        book.release_resources()


def parse(data, limits):
    kind = "pdf" if data.startswith(b"%PDF-") else "ole" if data.startswith(OLE) else "zip"
    try:
        if len(data) > limits["max_document_bytes"]:
            raise Rejected("size_limit")
        if kind == "ole":
            try:
                result = _hwp_preview(data, limits)
            except Rejected as exc:
                if str(exc) != "unsupported_ole":
                    raise
                result = _xls(data, limits)
        else:
            result = _pdf(data, limits) if kind == "pdf" else _zip(data, limits)
        if not result.get("error") and not any(text.strip() for text in result.get("pages", [])):
            result["error"] = "no_text"
        return result
    except Rejected as exc:
        return {"format": kind, "error": str(exc)}
    except Exception:
        # 파서 예외에 원문·URL·인증값이 들어 있을 수 있으므로 예외 문자열은 전달하지 않는다.
        return {"format": kind, "error": "invalid_document"}


if __name__ == "__main__":
    limits = json.loads(sys.argv[1])
    data = sys.stdin.buffer.read(limits["max_document_bytes"] + 1)
    result = parse(data, limits)
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
