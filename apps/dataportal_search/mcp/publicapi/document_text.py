"""문서 파서의 수명·안전한 글·기존 match를 이용한 본문 주변 읽기."""
from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

from .readable_text import _readable_values
from .selection import RowSelection
from .service_key import redact_response_urls


_ERRORS = {
    "processing": "PDF 범위 추출 작업이 진행 중입니다. 같은 범위로 진행을 확인하세요.",
    "page_range": "요청한 PDF 물리 쪽 범위가 문서 밖입니다. 전체 쪽수와 요청 범위를 확인하세요.",
    "encrypted": "암호가 걸린 문서라 읽지 않았습니다.",
    "protected": "보호된 HWP 문서라 읽지 않았습니다.",
    "no_text": "문서에서 글을 추출하지 못했습니다. 원본의 본문과 파일 형식을 확인하세요.",
    "timeout": "문서 파서 시간 상한을 넘어 종료했습니다.",
    "size_limit": "문서 내려받기 크기 상한을 넘어 중단했습니다.",
    "unpacked_limit": "문서 압축 풀기 크기 상한을 넘어 읽지 않았습니다.",
    "entries_limit": "문서 압축 항목 수 상한을 넘어 읽지 않았습니다.",
    "depth_limit": "문서의 경로·XML 깊이 상한을 넘어 읽지 않았습니다.",
    "text_limit": "문서 본문 글자 수 상한을 넘어 읽지 않았습니다.",
    "pages_limit": "문서 쪽·슬라이드 수 상한을 넘어 읽지 않았습니다.",
    "xml_declaration": "DTD·엔티티 선언이 있는 문서는 읽지 않습니다.",
    "unsupported_zip": "본문 XML이 없는 ZIP은 읽지 않습니다.",
    "unsupported_ole": "이 OLE 파일에서 HWP 5 미리보기나 XLS 저장값을 읽지 못했습니다. 옛 HWP 전체 본문·DOC는 지원하지 않습니다.",
    "invalid_document": "문서 구조를 해석하지 못했습니다.",
}


def document_signature(head: bytes) -> bool:
    return head.startswith((b"%PDF-", b"PK\x03\x04", b"PK\x05\x06", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"))


async def extract_document(data: bytes, limits, *, timeout: float, page_start=None, page_end=None):
    """네트워크·임시 파일 없이 stdin/stdout만 쓰는 자식 파서를 상한에서 종료한다."""
    process = None

    async def read():
        nonlocal process
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        options = asdict(limits)
        if page_start is not None:
            options.update(page_start=page_start, page_end=page_end or page_start)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(Path(__file__).with_name("document_parser.py")),
            json.dumps(options), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            creationflags=flags,
        )
        output, _ = await process.communicate(data)
        if process.returncode or len(output) > limits.max_document_chars * 6 + 128 * limits.max_document_pages:
            return {"error": "invalid_document"}
        try:
            return json.loads(output)
        except (ValueError, UnicodeError):
            return {"error": "invalid_document"}

    try:
        return await asyncio.wait_for(read(), max(0.001, timeout))
    except asyncio.TimeoutError:
        return {"error": "timeout"}
    except OSError:
        return {"error": "invalid_document"}
    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.communicate()


def document_error(reader, service_id, operation, status, content_type, document):
    code = document.get("error", "invalid_document")
    message = _ERRORS.get(code, _ERRORS["invalid_document"])
    if code == "no_text" and document.get("format") == "pdf":
        message = "PDF에서 글을 추출하지 못했습니다. 글 층 유무는 확인되지 않았으며 OCR은 지원하지 않습니다."
    elif code == "no_text" and document.get("format") == "pptx":
        message = "PPTX 슬라이드·노트에 읽을 글 층이 없습니다. 이미지 안 글자는 읽지 않습니다."
    if code == "size_limit":
        size = document.get("actual_bytes")
        actual = f"{'최소 ' if document.get('size_is_lower_bound') else ''}{size}바이트" if size is not None else "미확인"
        message = f"문서 크기 상한 {reader.limits.max_document_bytes}바이트를 넘었습니다(실제 크기 {actual})."
    result = reader._failed(service_id, operation, status, content_type, message)
    result.summary["document"] = {"format": document.get("format", "unknown"), "status": code}
    if code == "size_limit":
        result.summary["document"].update(max_bytes=reader.limits.max_document_bytes,
                                         **{key: document[key] for key in ("actual_bytes", "size_is_lower_bound") if key in document})
    result.summary["failure_cause"] = code if code in ("timeout", "processing") else "too_large" if code.endswith("limit") else "parse"
    return result


def clean_document_pages(reader, pages):
    cleaned = []
    for page in pages:
        safe, _ = redact_response_urls(reader._mask(page))
        safe = _readable_values(safe, set())
        safe, _ = redact_response_urls(reader._mask(safe))
        cleaned.append(safe)
    return cleaned


def _passages(text, alternatives):
    """기존 |·* 조건을 문단에 적용하고 앞뒤 600자씩 보인다. 최대 8곳이며 누락 가능성을 알린다."""
    ranges, position, matches = [], 0, 0
    # 긴 한 문단도 검사·응답 크기를 제한한다. 앞뒤가 잘린 낱말을 놓치지 않게 200자 겹친다.
    while position < len(text):
        end = min(len(text), position + 2000)
        newline = text.rfind("\n", position + 200, end)
        if newline > position:
            end = newline + 1
        block = text[position:end]
        def contains(pattern):
            # 기존 *·| 뜻을 유지하되 긴 글에는 역추적 정규식을 돌리지 않는다.
            cursor = 0
            for part in pattern.split("*"):
                if part:
                    found = block.find(part, cursor)
                    if found < 0:
                        return False
                    cursor = found + len(part)
            return True

        if any(contains(alt) for alt in alternatives):
            matches += 1
            start, stop = max(0, position - 600), min(len(text), end + 600)
            if ranges and start <= ranges[-1][1] and stop - ranges[-1][0] <= 3900:
                ranges[-1] = (ranges[-1][0], stop)
            elif len(ranges) < 8:
                # 겹친 범위를 중복해서 보이지 않는다.
                start = max(start, ranges[-1][1]) if ranges else start
                if start < stop:
                    ranges.append((start, min(stop, start + 3900)))
        if end >= len(text):
            break
        position = max(position + 1, end - 200) if newline <= position else end
    return ranges, matches


def passage_view(full, spans, alternatives):
    """C1의 구간 선택·이어 읽기를 문서 읽기 두 경로에서 같이 쓴다."""
    ranges, matched = _passages(full, alternatives)
    combined, shown_spans, ends = '', [], []
    for start, end in ranges:
        if combined:
            combined += '\n\n[…]\n\n'
        offset = len(combined)
        combined += full[start:end]
        ends.append(len(combined))
        for page_start, page_end, page in spans:
            if page_start < end and page_end > start:
                shown_spans.append((offset + max(0, page_start - start), offset + min(end, page_end) - start, page))
    matched_pages = [page for start, end, page in spans if _passages(full[start:end], alternatives)[1]]
    return combined, shown_spans, {'matched_blocks': matched, 'matched_pages': matched_pages,
        'returned_passages': len(ranges), 'passage_ends': ends, 'passages_only': True}


def passage_window(text, spans, info, offset, limit=4000):
    start = max(0, offset)
    end = min(len(text), start + limit)
    ends = [stop for stop in info.get('passage_ends', []) if start < stop <= end]
    if ends:
        end = ends[-1]
    pages = [page for left, right, page in spans if left < end and right > start]
    return {'content': text[start:end], 'text_offset': start,
            'next_offset': end if end < len(text) else None, 'total_chars': len(text),
            'text_sha256': hashlib.sha256(text.encode()).hexdigest(),
            'page_range': [min(pages), max(pages)] if pages else None,
            **info, 'selected_passages': len(info.get('passage_ends', [])),
            'returned_passages': len(ends)}


def interpret_document(reader, service_id, operation, status, content_type, text, document, selection):
    """가림·본문 정리는 기존 경로를 쓰고 결과 한 행을 기존 긴 글 투영에 넘긴다."""
    # 캐시에도 정리·가림이 끝난 글만 들어 있다. 재해석 때 엔티티를 다시 풀지 않는다.
    cleaned = json.loads(text)
    full, spans = "", []
    numbered = document.get("page_numbers", False)
    physical_pages = document.get("physical_pages")
    for index, page in enumerate(cleaned, 1):
        if physical_pages is not None:
            index = physical_pages[index - 1]
        start = len(full)
        full += (f"[쪽 {index}]\n" if numbered else "") + page + "\n\n"
        if numbered:
            spans.append((start, len(full), index))
    selection = selection or RowSelection()
    original = selection
    ranges = [(0, len(full))]
    match_info = {}
    if len(selection.match) == 1 and selection.match[0][0].lower() == "content":
        combined, shown_spans, match_info = passage_view(full, spans, selection.match[0][1])
        selection = replace(selection, match=())
        ranges = bool(match_info['returned_passages'])
    else:
        combined, shown_spans = full, spans
    # 문서 글을 CSV로 오인하지 않게 JSON 행으로 만들고 기존 가림·행 선택·요약을 그대로 거친다.
    result = reader._interpret(service_id, operation, status, "application/json",
                               json.dumps({"items": [{"content": combined}] if ranges else []}, ensure_ascii=False),
                               selection=selection, document_clean=True)
    info = {**document, "status": document.get("read_status", "available"), "total_chars": len(full),
            "sha256": hashlib.sha256(full.encode("utf-8")).hexdigest(), **match_info,
            "note": ("match는 낱말 주변을 최대 8곳만 보여 줍니다. " if match_info else "") +
                    "본문은 content입니다. fields=['content']·text_offset=0으로 이어 읽고 match={'content':'*낱말*'}로 주변을 찾으세요."}
    if match_info:
        info['search_complete'] = document.get('search_complete', not document.get('partial', False))
        info['search_scope'] = document.get('search_scope', 'document' if info['search_complete'] else 'available_text')
    if document.get("format") == "pdf" and document.get("partial"):
        info["note"] = document.get("range_note", "선택 범위의 완료 쪽만 읽었습니다.") + " " + info["note"]
    elif document.get("partial"):
        info["note"] = "옛 HWP의 PrvText 미리보기 일부만 읽었습니다. 전체 본문·표·쪽 번호는 확인하지 못했습니다. " + info["note"]
    if document.get("format") == "xlsx":
        info["note"] = "xlsx 전량 질의·집계는 query_file_data를 먼저 쓰고, 표로 만들지 못하면(read_failed) call_public_api로 글을 읽으세요. " + info["note"]
    result.summary["document"] = info
    if original:
        described = original.describe()
        if "match" in described:
            described["match"] = {name: reader._mask(value) for name, value in described["match"].items()}
        result.summary["selection"], _ = redact_response_urls(described)
    return replace(result, content_type=content_type, document_spans=tuple(shown_spans))
