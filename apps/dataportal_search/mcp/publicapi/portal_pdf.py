"""저장 명세의 포털 PDF만 결속한다. 기관 주소 발견·권한 경로는 재사용하지 않는다."""
from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from ..agency_pdf import PdfReads
from .document_text import clean_document_pages, document_error


class PortalPdfReads:
    def __init__(self, reader):
        self.reader = reader
        self._locks = {}
        # 기관 PDF보다 작은 기존 포털 문서 한도를 원본 캐시 전체에도 적용한다.
        self.pdf = PdfReads(reader.limits, extract=self.extract,
                            clean=lambda text: clean_document_pages(reader, [text])[0],
                            cache_bytes=reader.limits.max_document_bytes,
                            work_timeout=reader.limits.document_timeout_seconds)

    @asynccontextmanager
    async def lock(self, key):
        entry = self._locks.setdefault(key, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if not entry[1]:
                self._locks.pop(key, None)

    @staticmethod
    async def extract(*args, **kwargs):
        from .transport import extract_document
        return await extract_document(*args, **kwargs)

    @staticmethod
    def key(service_id, operation, url):
        # 인자·키는 해시에만 들어가고 외부 응답에는 싣지 않는다. 조회기마다 캐시가 따로 있다.
        return hashlib.sha256(repr((service_id, operation, url)).encode()).hexdigest()

    def put(self, key, data, status, content_type):
        self.pdf.put(key, {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
                          "retrieved_at": datetime.now(timezone.utc).isoformat()}, data)
        entry = self.pdf.entries[key]
        entry.update(status=status, content_type=content_type)

    @staticmethod
    def remaining(entry):
        if entry['total'] is None:
            return None
        ranges = []
        for page in range(1, entry['total'] + 1):
            if page in entry['pages']:
                continue
            if ranges and ranges[-1][1] + 1 == page:
                ranges[-1][1] = page
            else:
                ranges.append([page, page])
        return ranges

    def failure(self, key, service_id, operation):
        entry = self.pdf.entries[key]
        self.pdf.entries.move_to_end(key)
        result = document_error(self.reader, service_id, operation, entry['status'], entry['content_type'],
                                {"format": "pdf", "error": entry['full_error']})
        remaining = self.remaining(entry)
        first = remaining[0][0] if remaining else 1
        count = min(5, entry['total'] - first + 1) if entry['total'] else 5
        result.summary['document'].update(source=entry['meta'], partial=True,
            progress={"requested_pages": [first, first + count - 1], "completed_pages": sorted(entry['pages']),
                      "failed_pages": [{'page': p, 'cause': cause} for p, cause in sorted(entry['errors'].items())],
                      "unread_pages": [p for p in range(first, first + count) if p not in entry['pages'] and p not in entry['errors']],
                      "total_pages": entry['total'], "document_complete": remaining == [],
                      "remaining_ranges": remaining, "failed_operation": "full_document"},
            resume={"page_start": first, "page_count": count} if remaining != [] else None)
        result.summary['provider_requests'] = 0
        return result

    async def read(self, key, service_id, operation, selection, requested):
        first, count, retry = requested
        full_search = first is None
        entry = self.pdf.entries[key]
        state = await self.pdf.read(key, first, count, 0, '', retry)
        progress = state['progress']
        # 범위 밖의 미완료 쪽도 전체 문서 진행과 구분해 알린다.
        total = progress['total_pages']
        progress['remaining_ranges'] = self.remaining(entry)
        next_page = progress['next_page']
        if next_page is None and total is None and not full_search:
            next_page = first + count
        resume = ({"page_start": next_page, "page_count": min(count, total - next_page + 1) if total else count}
                  if next_page is not None and next_page <= self.reader.limits.max_document_pages else None)
        completed = progress['completed_pages']
        document = {"format": "pdf", "page_numbers": True, "physical_pages": completed,
                    "total_pages": total, "partial": total is None or len(completed) != total,
                    "progress": progress, "resume": resume, "job_id": state['job_id'],
                    "read_status": state['status'], "source": entry['meta'],
                    "search_scope": 'document' if full_search else 'page_range',
                    "search_complete": full_search and total is not None and len(completed) == total,
                    "matched_pages": [],
                    "range_note": "선택 범위의 완료 쪽만 읽었습니다. match·text_offset은 이 범위 안에만 적용됩니다. "
                                  "document_complete는 캐시의 완료 상태이며 이번 본문이 전체라는 뜻은 아닙니다. "
                                  "같은 범위로 진행을 확인하고 resume으로 다음 범위를 읽으세요. "
                                  "실패 쪽은 자동 반복하지 않으며 retry_failed=true로 명시해 재시도합니다. "
                                  "빈 쪽은 글 층이 없을 수 있고 OCR은 지원하지 않습니다. "
                                  "원본·완료 쪽은 현재 조회기의 메모리 캐시 안에서만 보존됩니다."}
        if full_search:
            document['range_note'] = ('문서 전체의 완료 쪽에서 찾습니다. 같은 match로 진행을 확인하세요. '
                                      'search_complete=false이면 전체 문서의 부재를 뜻하지 않습니다. '
                                      '실패 쪽은 page_start·retry_failed=true로 재시도하세요.')
        if completed:
            result = self.reader._interpret(service_id, operation, entry['status'], entry['content_type'],
                json.dumps([entry['pages'][p] for p in completed], ensure_ascii=False),
                selection=selection, document=document)
        else:
            cause = (progress['failed_pages'] or [{}])[0].get('cause', 'processing' if state['status'] == 'processing' else 'page_range')
            result = document_error(self.reader, service_id, operation, entry['status'], entry['content_type'],
                                    {"format": "pdf", "error": cause})
            result.summary['document'].update(document)
        result.summary['provider_requests'] = 0
        return result

    async def aclose(self):
        tasks = self.pdf.live_tasks()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.pdf.entries.clear()
