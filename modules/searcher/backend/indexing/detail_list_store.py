"""목록 파생 세대의 행·역색인 저장. 문서 BM25와 통계를 공유하지 않는다."""
import json
import math
import threading
from array import array
from collections import Counter
from collections.abc import Sequence

import numpy as np

from ..core.metadata_store import ReadDatabase, writer


def write_rows(path, records):
    conn = writer(path)
    try:
        with conn:
            conn.execute("CREATE TABLE items (ordinal INTEGER PRIMARY KEY, row_key TEXT UNIQUE, length INTEGER, payload TEXT)")
            conn.execute("CREATE TABLE postings (token TEXT, ordinal INTEGER, PRIMARY KEY(token,ordinal)) WITHOUT ROWID")
            conn.execute("CREATE TABLE identifiers (value TEXT, ordinal INTEGER, PRIMARY KEY(value,ordinal)) WITHOUT ROWID")
            for i, record in enumerate(records):
                row = record["row"]
                counter = Counter(t for values in record["terms"].values() for t in values)
                payload = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                conn.execute("INSERT INTO items VALUES (?,?,?,?)", (i, row["key"], sum(counter.values()), payload))
                conn.executemany("INSERT INTO postings VALUES (?,?)", ((token, i) for token in counter))
                conn.executemany("INSERT INTO identifiers VALUES (?,?)", ((value, i) for value in set([row["item_id"], *row["identifiers"].values()])))
            conn.execute("CREATE TABLE frequencies AS SELECT token,count(*) AS df FROM postings GROUP BY token")
            conn.execute("CREATE UNIQUE INDEX frequency_token ON frequencies(token)")
    finally:
        conn.close()


class IndexedRows(Sequence):
    def __init__(self, path):
        self.database = ReadDatabase(path)
        self.count = self.database.scalar("SELECT count(*) FROM items")
        self._average = self.database.scalar("SELECT coalesce(avg(length),0) FROM items")
        self._ranking = None
        self._ranking_lock = threading.Lock()

    def __len__(self):
        return self.count

    def __iter__(self):
        for (payload,) in self.database.rows("SELECT payload FROM items ORDER BY ordinal"):
            yield json.loads(payload)

    def __getitem__(self, index):
        row = next(self.database.rows("SELECT payload FROM items WHERE ordinal=?", (index,)), None)
        if row is None:
            raise IndexError(index)
        return json.loads(row[0])

    def average(self):
        return self._average

    def frequencies(self, tokens):
        tokens = list(tokens)
        result = dict.fromkeys(tokens, 0)
        for start in range(0, len(tokens), 500):
            batch = tokens[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            result.update(self.database.rows(f"SELECT token,df FROM frequencies WHERE token IN ({placeholders})", batch))
        return result

    def _prepare_ranking(self):
        """불변 세대의 점수·묶음 투영만 공유한다. 원문/호출/허락 payload는 보관하지 않는다."""
        with self._ranking_lock:
            if self._ranking is not None:
                return self._ranking
            postings, vocabulary, groups, lists = {}, {}, {}, {}
            keys = [None] * self.count
            lengths = np.empty(self.count, dtype=np.float64)
            group_codes = np.empty(self.count, dtype=np.uint32)
            list_codes = np.empty(self.count, dtype=np.uint32)
            for ordinal, length, payload in self.database.rows("SELECT ordinal,length,payload FROM items ORDER BY ordinal"):
                record = json.loads(payload)
                counter = Counter(t for values in record["terms"].values() for t in values)
                # 원래 Counter의 키 순서로 set 교집합을 재현하기 위한 작은 tuple.
                keys[ordinal] = tuple(vocabulary.setdefault(t, t) for t in counter)
                for token, frequency in counter.items():
                    if token not in postings:
                        postings[token] = array("I")
                    postings[token].extend((ordinal, frequency))
                row = record["row"]
                group = (row["service_id"], row["list_id"], " ".join(row["title"].split()))
                group_codes[ordinal] = groups.setdefault(group, len(groups))
                list_codes[ordinal] = lists.setdefault(record["list_key"], len(lists))
                lengths[ordinal] = length
            # 동점은 기존 row.key 문자열 순서. 큰 문자열은 캐시에 복제하지 않는다.
            key_order = np.empty(self.count, dtype=np.uint32)
            for rank, (ordinal,) in enumerate(self.database.rows("SELECT ordinal FROM items ORDER BY row_key")):
                key_order[ordinal] = rank
            norm = 1.2 * (0.25 + 0.75 * lengths / (self._average or 1))
            self._ranking = postings, keys, group_codes, list_codes, lists, key_order, norm
            return self._ranking

    def _selected_ordinals(self, tokens, identifier, eligible, limit):
        if not eligible:
            return np.empty(0, dtype=np.uint32)
        postings, keys, groups, list_codes, lists, key_order, norm = self._prepare_ranking()
        allowed = np.zeros(len(lists), dtype=bool)
        for key in eligible:
            if key in lists:
                allowed[lists[key]] = True
        scores = np.zeros(self.count, dtype=np.float64)
        hits = np.zeros(self.count, dtype=np.uint32)
        contributions = {}
        for token in tokens:
            posting = postings.get(token)
            if posting is None:
                continue
            pairs = np.frombuffer(posting, dtype=np.uint32).reshape(-1, 2)
            ordinals = pairs[:, 0]
            frequency = pairs[:, 1].astype(np.float64)
            df = len(ordinals)
            idf = math.log(1 + (self.count - df + 0.5) / (df + 0.5))
            values = np.zeros(self.count, dtype=np.float64)
            # Python 원식과 같은 연산 순서. FMA/재결합/float32를 사용하지 않는다.
            values[ordinals] = idf * frequency * 2.2 / (frequency + norm[ordinals])
            scores += values
            hits[ordinals] += 1
            contributions[token] = values
        exact = np.zeros(self.count, dtype=bool)
        for (ordinal,) in self.database.rows("SELECT ordinal FROM identifiers WHERE value=?", (identifier,)):
            exact[ordinal] = True
        indices = np.flatnonzero(allowed[list_codes] & ((hits > 0) | exact))
        if not len(indices):
            return indices
        order = indices[np.lexsort((key_order[indices], -scores[indices], ~exact[indices]))]
        _, first = np.unique(groups[order], return_index=True)
        representatives = order[np.sort(first)[:limit + 1]]
        boundary = representatives[-1]
        # 양수 합의 두 가산 순서 차이를 감싼다. 두 항 이하는 가산 순서도 동일한 값이다.
        # gamma_n보다 넓게 잡고, 경계에 닿는 행은 Counter 키 순서로 정확히 다시 더한다.
        error = np.where(hits > 2, scores * (8 * len(tokens) * np.finfo(np.float64).eps), 0)
        lower = scores[boundary] - error[boundary]
        possible = indices[(exact[indices] > exact[boundary]) |
                           ((exact[indices] == exact[boundary]) & (scores[indices] + error[indices] >= lower))]
        for index in possible[hits[possible] > 2]:
            score = 0.0
            for token in tokens & dict.fromkeys(keys[index]).keys():
                score += float(contributions[token][index])
            scores[index] = score
        order = possible[np.lexsort((key_order[possible], -scores[possible], ~exact[possible]))]
        _, first = np.unique(groups[order], return_index=True)
        selected_groups = groups[order[np.sort(first)[:limit + 1]]]
        # 같은 제목의 모든 적중을 돌려줘 count/대안/중복 ID 계약을 유지한다.
        return indices[np.isin(groups[indices], selected_groups)]

    def candidates(self, tokens, identifier, *, eligible=None, limit=None):
        if eligible is not None and limit is not None:
            indices = self._selected_ordinals(tokens, identifier, eligible, limit)
            for start in range(0, len(indices), 500):
                batch = [int(i) for i in indices[start:start + 500]]
                placeholders = ",".join("?" for _ in batch)
                sql = f"SELECT ordinal,length,payload FROM items WHERE ordinal IN ({placeholders}) ORDER BY ordinal"
                for ordinal, length, payload in self.database.rows(sql, batch):
                    record = json.loads(payload)
                    counter = Counter(t for values in record["terms"].values() for t in values)
                    yield ordinal, record, length, counter
            return
        placeholders = ",".join("?" for _ in tokens) or "NULL"
        sql = ("SELECT ordinal,length,payload FROM items WHERE ordinal IN ("
               f"SELECT ordinal FROM postings WHERE token IN ({placeholders}) UNION "
               "SELECT ordinal FROM identifiers WHERE value=?) ORDER BY ordinal")
        for ordinal, length, payload in self.database.rows(sql, (*tokens, identifier)):
            record = json.loads(payload)
            counter = Counter(t for values in record["terms"].values() for t in values)
            yield ordinal, record, length, counter
