"""상세 설명의 질의 근거를 원문 좌표 그대로 검색 응답에 붙인다."""

from .lexical_retriever import query_tokens, tokenize


def description_snippets(description: str, query: str) -> list[dict]:
    tokens = set(query_tokens(query))
    if not tokens or len(description) <= 80:
        return []
    prefix = tokens.intersection(tokenize(description[:80]))
    candidates = []
    # 반 창씩 겹쳐 경계의 낱말도 찾는다. 고른 구간끼리는 겹치지 않는다.
    for offset in range(80, len(description), 80):
        text = description[offset:offset + 160]
        matched = tokens.intersection(tokenize(text))
        if matched:
            candidates.append((offset, text, matched))
    selected, covered = [], set(prefix)
    while candidates and len(selected) < 2:
        best = max(candidates, key=lambda item: (len(item[2] - covered), len(item[2]), -item[0]))
        if not best[2] - covered:
            break
        offset, text, matched = best
        selected.append({"offset": offset, "text": text})
        covered.update(matched)
        candidates = [item for item in candidates
                      if item[0] + len(item[1]) <= offset or item[0] >= offset + len(text)]
    return sorted(selected, key=lambda item: item["offset"])
