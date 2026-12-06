"""조회기 하나 안에서 성공 원응답을 잠시 보관한다. 키·사용자 사이에는 공유하지 않는다."""
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import asyncio
import time

from ...config import RESPONSE_CACHE_TTL_SECONDS, RESPONSE_CACHE_MAX_BYTES


class ResponseCache:
    def __init__(self, ttl_seconds=RESPONSE_CACHE_TTL_SECONDS, max_bytes=RESPONSE_CACHE_MAX_BYTES, clock=time.monotonic):
        self.ttl_seconds = ttl_seconds
        self.max_bytes = max_bytes
        self._clock = clock
        self._entries = OrderedDict()
        self._bytes = 0
        self._locks = {}

    @asynccontextmanager
    async def lock(self, identity):
        entry = self._locks.setdefault(identity, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if not entry[1]:
                self._locks.pop(identity, None)

    def get(self, identity):
        entry = self._entries.get(identity)
        if entry is None:
            return None
        saved, fetched_at, size, payload = entry
        age = max(0, self._clock() - saved)
        if age >= self.ttl_seconds:
            self._entries.pop(identity)
            self._bytes -= size
            return None
        self._entries.move_to_end(identity)
        return dict(payload), {'hit': True, 'fetched_at': fetched_at, 'age_seconds': round(age, 3), 'ttl_seconds': self.ttl_seconds}

    def put(self, identity, payload):
        size = len(payload['text'].encode('utf8')) + 512
        if self.ttl_seconds <= 0 or size > self.max_bytes:
            return
        old = self._entries.pop(identity, None)
        if old:
            self._bytes -= old[2]
        while self._entries and (self._bytes + size > self.max_bytes or len(self._entries) >= 64):
            _, removed = self._entries.popitem(last=False)
            self._bytes -= removed[2]
        self._entries[identity] = (self._clock(), datetime.now(timezone.utc).isoformat(), size, dict(payload))
        self._bytes += size
