"""실제 수신 응답의 문서 주소를 조회기·요청·수신 지문에 묶는다. 디스크에는 쓰지 않는다."""
from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections import OrderedDict
from datetime import datetime
from urllib.parse import parse_qsl, unquote, urlsplit

from .publicapi.spec import checked_url
from .publicapi.models import PublicApiError


LINKS_PER_RESPONSE = 20
LINK_TTL_SECONDS = 300
_EXTENSION = re.compile(r'\.(pdf|hwp|hwpx|docx|odt|pptx|xlsx)$', re.I)


def document_candidates(rows):
    """필드 이름 대신 같은 객체의 문자열 값·주소 경로·쿼리 값만 본다."""
    found = OrderedDict()

    def filename(value):
        if not isinstance(value, str):
            return None
        name = unquote(value).strip()
        extension = _EXTENSION.search(name)
        if extension:
            return name.rsplit('/', 1)[-1][:200], extension[1].lower()

    def walk(node):
        if len(found) >= LINKS_PER_RESPONSE:
            return
        if isinstance(node, dict):
            names = [name for value in node.values() if isinstance(value, str)
                     and not value.strip().lower().startswith(('http:', 'https:')) and (name := filename(value))]
            for value in node.values():
                if not isinstance(value, str) or len(value) > 8192 or not value.strip().lower().startswith(('http://', 'https://')):
                    continue
                try:
                    target = checked_url(value)
                    parts = urlsplit(target)
                    name = filename(parts.path) or next((name for _, v in parse_qsl(parts.query)
                                                        if (name := filename(v))), None)
                    # 여러 이름 중 임의의 하나를 주소에 결속하지 않는다.
                    name = name or (names[0] if len(names) == 1 else None)
                    if name and target not in found:
                        found[target] = {'name': name[0], 'extension': name[1], 'url': target}
                except (PublicApiError, ValueError):
                    continue
                if len(found) >= LINKS_PER_RESPONSE:
                    return
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
                if len(found) >= LINKS_PER_RESPONSE:
                    break
    walk(rows)
    return list(found.values())


class ResponseDocuments:
    def __init__(self):
        self.receipts = OrderedDict()
        self.links = OrderedDict()
        self._reader = None

    @property
    def reader(self):
        # 읽을 때만 문서 조회기를 만든다. 응답 관찰 경로가 MCP 도구층(SDK)에 묶이지 않게 한다.
        if self._reader is None:
            from .agency_documents import AgencyDocuments
            self._reader = AgencyDocuments()
        return self._reader

    @staticmethod
    def identity(receipt):
        return tuple(receipt.get(key, '') for key in ('sha256', 'request_sha256', 'received_at'))

    def prune(self):
        now = time.time()
        for store in (self.receipts, self.links):
            for key, entry in list(store.items()):
                if entry['expires'] <= now:
                    del store[key]

    def observe(self, receipt, rows):
        self.prune()
        key = self.identity(receipt)
        if key in self.receipts or not receipt.get('request_sha256'):
            return
        expires = datetime.fromisoformat(receipt['received_at']).timestamp() + LINK_TTL_SECONDS
        if expires <= time.time():
            return
        candidates = document_candidates(rows)
        if candidates:
            self.receipts[key] = {'expires': expires, 'candidates': candidates}
            while len(self.receipts) > 128:
                self.receipts.popitem(last=False)

    def issue(self, result, book):
        self.prune()
        links, seen = [], set()
        for receipt in result.source_receipts:
            identity = self.identity(receipt)
            entry = self.receipts.get(identity)
            if entry is None:
                continue
            for candidate in entry['candidates']:
                url = candidate['url']
                if url in seen:
                    continue
                seen.add(url)
                binding = (result.service_id, book, identity, url)
                token = next((token for token, saved in self.links.items() if saved['binding'] == binding), None)
                if token is None:
                    token = 'response_' + secrets.token_hex(16)
                    self.links[token] = {'binding': binding, 'expires': entry['expires'], 'url': url}
                links.append({key: candidate[key] for key in ('name', 'extension')} | {'link_id': token})
                if len(links) >= LINKS_PER_RESPONSE:
                    break
            if len(links) >= LINKS_PER_RESPONSE:
                break
        while len(self.links) > 2000:
            self.links.popitem(last=False)
        return links

    async def read(self, sid, book, token, **kwargs):
        self.prune()
        entry = self.links.get(token)
        if entry is None or entry['binding'][:2] != (sid, book):
            raise PublicApiError('이 요청·수신 응답에 결속된 유효한 link_id가 아닙니다. 원래 API 응답을 다시 읽으세요.')
        return await self.reader.read(sid, entry['url'], expected_document=True, **kwargs)

    async def aclose(self):
        if self._reader is not None:
            tasks = self._reader.pdf.live_tasks()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._reader.pdf.entries.clear()
            self._reader.cache.clear()
        self.links.clear()
        self.receipts.clear()
