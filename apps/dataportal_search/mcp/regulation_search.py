"""행정규칙·자치법규 공급 계약. 전송·인증·캐시 예산은 법령 조회기 하나를 공유한다."""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlencode

import httpx

from . import law_search, outcome
from .publicapi.models import PublicApiError


# 법정동 코드가 아닌 기관코드다. 2026-11-18 org 목록 실측: 시·도명, 줄임, 코드, 확인 여부, 교육청 코드, (구) 표기.
# 교육청 코드는 빈 값만 미확인이며, 광주·전남은 시·도와 교육청 모두 (구) 기관명으로 확인했다.
_JURISDICTIONS = (
    ('서울특별시', '서울', '6110000', False, '7010000', False),
    ('부산광역시', '부산', '6260000', True, '7150000', False),
    ('대구광역시', '대구', '6270000', False, '7240000', False),
    ('인천광역시', '인천', '6280000', False, '7310000', False),
    ('광주광역시', '광주', '6290000', True, '7380000', True),
    ('대전광역시', '대전', '6300000', True, '7430000', False),
    ('울산광역시', '울산', '6310000', False, '7480000', False),
    ('세종특별자치시', '세종', '5690000', True, '9300000', False),
    ('경기도', '경기', '6410000', True, '7530000', False),
    ('강원특별자치도', '강원', '6530000', True, '', False),
    ('충청북도', '충북', '6430000', False, '8000000', False),
    ('충청남도', '충남', '6440000', False, '8140000', False),
    ('전북특별자치도', '전북', '6540000', True, '', False),
    ('전라남도', '전남', '6460000', True, '8490000', True),
    ('경상북도', '경북', '6470000', False, '8750000', False),
    ('경상남도', '경남', '6480000', False, '9010000', False),
    ('제주특별자치도', '제주', '6500000', True, '9290000', False),
)
_FORMER_AGENCY_NOTE = '기관명이 (구) 표기: 통합·명칭 변경 전 기관일 수 있음, 현행 기관의 규정은 확인 필요'
_CORPORA = {'administrative_rule': ('admrul', '행정규칙일련번호', 'ID'),
            'ordinance': ('ordin', '자치법규일련번호', 'MST')}
_CAUTION = '위임 관계·적용 여부는 서버가 판정하지 않는다. 원문·기관·시행일·예외를 확인하세요.'


def _request(message):
    return PublicApiError(message, cause='request')


def _provider():
    return PublicApiError('행정규칙·자치법규 XML 계약과 다른 응답입니다. 인증·점검·형식 변경을 확인하세요. 0건으로 취급하지 않습니다.', cause='provider')


def _jurisdiction(value):
    if not isinstance(value, str):
        raise _request('jurisdiction은 시·도 이름 문자열입니다.')
    if not value:
        return '', '', '', ''
    for name, short, code, verified, education_code, former in _JURISDICTIONS:
        note = ('org 실조회 확인.' if verified else 'org 실조회 미확인.')
        if former:
            note += ' ' + _FORMER_AGENCY_NOTE
        for prefix in (name, short):
            if value == prefix:
                return name, code, '', note
            if value.startswith(prefix):
                suffix = value[len(prefix):]
                if suffix == '교육청':
                    note = 'org 실조회 확인.' if education_code else '코드 미확인, 받은 쪽 안에서만 거름.'
                    if former:
                        note += ' ' + _FORMER_AGENCY_NOTE
                    return name + suffix, education_code, name + suffix, note
                # 시·군·구/교육지원청은 상위 시·도만 전송하고 받은 쪽 안에서 기관명으로 거른다.
                if re.fullmatch(r'(?: [가-힣]+(?:시|군|구)(?: [가-힣]+구)?| [가-힣]+(?:교육청|교육지원청))', suffix):
                    return name, code, name + suffix, note
    raise _request('지원 jurisdiction: ' + ', '.join(row[0] for row in _JURISDICTIONS) +
                   '. 시·군·구·교육청은 상위 시·도 이름을 함께 쓰세요. sborg 코드는 확인 필요입니다.')


def _source_url(corpus, serial):
    # 공급자가 반환한 OC 포함 상세 링크를 재사용하지 않는다.
    path, key = ('admRulInfoP.do', 'admRulSeq') if corpus == 'administrative_rule' else ('ordinInfoP.do', 'ordinSeq')
    return 'https://www.law.go.kr/LSW/' + path + '?' + urlencode({key: serial})


def _text(node, tag):
    return law_search._safe((node.findtext(tag) or '').strip())


def _administrative_body(root):
    basic = root.find('행정규칙기본정보')
    if root.tag != 'AdmRulService' or basic is None or not _text(basic, '행정규칙명'):
        raise _provider()
    meta = {key: _text(basic, tag) for key, tag in (
        ('name', '행정규칙명'), ('kind', '행정규칙종류'), ('agency', '소관부처명'),
        ('department', '담당부서기관명'), ('phone', '전화번호'), ('effective_date', '시행일자'),
        ('current', '현행여부'), ('article_format', '조문형식여부'))}
    units = []
    for node in root.findall('조문내용'):
        text = law_search._safe(''.join(node.itertext()).strip())
        # 명시된 Y에서만 실제 제N조 머리말을 나눈다. 통짜 글에는 번호를 만들지 않는다.
        headings = list(re.finditer(r'(?m)^\s*(제([1-9][0-9]*)조(?:의([1-9][0-9]*))?)(?=[(（\s]|$)', text)) if meta['article_format'] == 'Y' else []
        if not headings:
            units.append({'kind': 'text', 'number': '', 'title': '', 'content': text})
            continue
        if text[:headings[0].start()].strip():
            units.append({'kind': 'text', 'number': '', 'title': '', 'content': text[:headings[0].start()].strip()})
        for index, hit in enumerate(headings):
            end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
            content = text[hit.start():end].strip()
            title = re.match(r'제\d+조(?:의\d+)?\s*[(（]([^）)]*)[）)]', content)
            units.append({'kind': 'article', 'number': hit[2] + ('의' + hit[3] if hit[3] else ''),
                          'title': title[1] if title else '', 'content': content})
    return meta, units


def _ordinance_body(root):
    basic = root.find('자치법규기본정보')
    if root.tag != 'LawService' or basic is None or not _text(basic, '자치법규명'):
        raise _provider()
    meta = {key: _text(basic, tag) for key, tag in (
        ('name', '자치법규명'), ('kind', '자치법규종류'), ('agency', '지자체기관명'),
        ('department', '담당부서명'), ('phone', '전화번호'), ('effective_date', '시행일자'),
        ('current', '현행여부'))}
    units = []
    for node in root.findall('조문/조'):
        number, kind = '', 'text'
        content = _text(node, '조내용')
        if _text(node, '조문여부') == 'Y':
            stored = _text(node, '조문번호')
            if not re.fullmatch(r'[0-9]{6}', stored) or int(stored[:4]) == 0:
                number, content = stored, ''
            else:
                number = str(int(stored[:4])) + ('의' + str(int(stored[4:])) if int(stored[4:]) else '')
            kind = 'article'
        units.append({'kind': kind, 'number': number, 'title': _text(node, '조제목'), 'content': content})
    return meta, units


def _body(raw, corpus):
    root = law_search._xml(raw)
    meta, units = _administrative_body(root) if corpus == 'administrative_rule' else _ordinance_body(root)
    for node in root.findall('.//부칙내용'):
        units.append({'kind': 'supplement', 'number': '', 'title': '부칙',
                      'content': law_search._safe(''.join(node.itertext()).strip())})
    for node in root.iter():
        if node.find('별표번호') is not None or node.find('별표제목') is not None:
            units.append({'kind': 'annex', 'number': _text(node, '별표번호'),
                          'title': _text(node, '별표제목'), 'content': _text(node, '별표내용')})
    return meta, units


class RegulationSearch:
    def __init__(self, shared):
        self.shared = shared

    async def search(self, query, corpus, jurisdiction='', scope='title', status='current', page=1, page_size=20):
        if not isinstance(corpus, str) or corpus not in _CORPORA:
            raise _request('corpus는 administrative_rule 또는 ordinance입니다.')
        if not isinstance(query, str) or not query.strip() or len(query) > 200 or any(ord(c) < 32 for c in query):
            raise _request('검색어는 제어문자 없는 1~200자입니다.')
        if scope not in ('title', 'body') or status != 'current':
            raise _request('scope는 title/body, status는 current만 지원합니다. 연혁(nw=2)은 확인 필요입니다.')
        if type(page) is not int or type(page_size) is not int or not 1 <= page <= 1000 or not 1 <= page_size <= 100:
            raise _request('page는 1~1000, page_size는 1~100입니다.')
        if corpus == 'administrative_rule' and jurisdiction:
            raise _request('행정규칙의 jurisdiction·부처코드는 지원하지 않습니다.')
        name, code, local_filter, jurisdiction_note = _jurisdiction(jurisdiction)
        target, serial_tag, _ = _CORPORA[corpus]
        params = {'target': target, 'type': 'XML', 'query': query.strip(), 'search': '1' if scope == 'title' else '2',
                  'nw': '1', 'page': str(page), 'display': str(page_size)}
        if code:
            params['org'] = code
        root = law_search._xml(await self.shared.fetch(params))
        expected, item_tag, fields = (
            ('AdmRulSearch', 'admrul', ('행정규칙명', '행정규칙종류', '소관부처명', '발령일자', '발령번호', '현행연혁구분'))
            if corpus == 'administrative_rule' else
            ('OrdinSearch', 'law', ('자치법규명', '자치법규종류', '지자체기관명', '공포일자', '공포번호', '현행연혁구분')))
        if root.tag != expected or _text(root, 'resultCode') != '00' or not _text(root, 'totalCnt').isdigit():
            raise _provider()
        total, rows, mismatch, received = int(_text(root, 'totalCnt')), [], 0, 0
        for node in root.findall(item_tag):
            received += 1
            serial = _text(node, serial_tag)
            if not re.fullmatch(r'[0-9]{1,20}', serial) or not _text(node, fields[0]):
                raise _provider()
            agency = _text(node, fields[2])
            agency_name = agency.removeprefix('(구)').lstrip()
            if name and not agency_name.startswith(name):
                mismatch += 1
                continue
            if local_filter and agency_name != local_filter:
                continue
            if agency.startswith('(구)') and _FORMER_AGENCY_NOTE not in jurisdiction_note:
                jurisdiction_note += ' ' + _FORMER_AGENCY_NOTE
            rows.append({'corpus': corpus, 'serial': serial, 'name': _text(node, fields[0]),
                         'kind': _text(node, fields[1]), 'agency': agency, 'issued_date': _text(node, fields[3]),
                         'issued_number': _text(node, fields[4]), 'effective_date': _text(node, '시행일자'),
                         'status': _text(node, fields[5]) or '확인 필요',
                         'regulation_ref': f'{corpus}:{serial}', 'source_url': _source_url(corpus, serial)})
        if total and not received and (page - 1) * page_size < total:
            raise _provider()
        more = received > 0 and page * page_size < total
        return {'ok': True, 'query': query.strip(), 'corpus': corpus, 'scope': scope, 'status_filter': status,
                'total': total, 'total_basis': '공급자 목록 전체 건수(받은 쪽 안의 기관명 필터 전)',
                'page': page, 'rows': rows, 'more': more, 'next_page': page + 1 if more else None,
                'jurisdiction': name, 'jurisdiction_check': 'mismatch' if mismatch else ('matched' if name else 'not_requested'),
                'excluded_mismatches': mismatch, 'received_rows': received,
                'jurisdiction_note': ('받은 쪽 안에서만 거름: ' + local_filter + '. ' if local_filter else '') +
                    jurisdiction_note.strip(),
                'source': {'provider': '법제처 국가법령정보센터', 'retrieved_at': datetime.now(timezone.utc).isoformat()},
                'body_fetched': False, 'note': _CAUTION}

    async def read(self, regulation_ref, article='', match='', text_offset=0):
        ref = re.fullmatch(r'(administrative_rule|ordinance):([0-9]{1,20})', regulation_ref) if isinstance(regulation_ref, str) else None
        if not ref:
            raise _request('regulation_ref는 search_regulations가 반환한 corpus:일련번호입니다. URL·target은 받지 않습니다.')
        corpus, serial = ref.groups()
        if not isinstance(article, str) or not isinstance(match, str) or (article and match):
            raise _request('article·match는 문자열이며 하나만 지정합니다.')
        number = ''
        if article:
            hit = re.fullmatch(r'(?:제)?([1-9][0-9]{0,3})(?:조)?(?:의([1-9][0-9]?))?', article)
            if not hit:
                raise _request('article은 제3조 또는 3, 제2조의2 형식입니다.')
            number = hit[1] + ('의' + hit[2] if hit[2] else '')
        if len(match) > 200 or (match and (not match.strip() or any(ord(c) < 32 for c in match))):
            raise _request('match는 제어문자 없는 1~200자입니다.')
        if type(text_offset) is not int or text_offset < 0 or (match and text_offset):
            raise _request('text_offset은 0 이상이며 match에는 0만 씁니다.')
        law_search._credential()
        shared = self.shared
        shared._prune_bodies()
        key = ('regulation', corpus, serial)
        entry = shared.bodies.get(key)
        if entry is None:
            target, _, serial_param = _CORPORA[corpus]
            try:
                raw = (await shared.fetch({'target': target, 'type': 'XML', serial_param: serial}, body=True)).encode('utf-8')
            except PublicApiError as exc:
                if exc.cause == 'too_large':
                    raise PublicApiError('행정규칙·자치법규 본문 수신 상한을 넘었습니다. 이 두 corpus의 조문별 서버 조회는 확인되지 않았으므로 공식 원문에서 확인하세요.', cause='too_large') from exc
                raise
            _body(raw, corpus)
            entry = {'raw': raw, 'bytes': len(raw), 'stored_at': time.monotonic(),
                     'retrieved_at': datetime.now(timezone.utc).isoformat()}
            shared.bodies[key] = entry
            shared._prune_bodies()
        else:
            shared.bodies.move_to_end(key)
        meta, units = _body(entry['raw'], corpus)
        if number:
            if corpus == 'administrative_rule' and meta['article_format'] != 'Y':
                raise _request('이 행정규칙은 통짜 글입니다. article 대신 match로 찾으세요.')
            units = [unit for unit in units if unit['kind'] == 'article' and unit['number'] == number]
            if not units:
                raise PublicApiError('요청한 조문이 없습니다. 본문의 실제 조문 번호를 확인하세요.', cause='not_found')
        # 전체 본문의 offset과 match 위치는 같은 가림·연결이 끝난 문자열을 기준으로 한다.
        parts, spans, position = [], [], 0
        for unit in units:
            content = unit['content'] or unit['title']
            end = position + len(content)
            spans.append((position, end, unit))
            parts.append(content)
            position = end + 2
        text = '\n\n'.join(parts)
        def index_entries(kind, start, end):
            return [{**law_search._unit_metadata(unit), 'text_offset': first, 'text_end': last}
                    for first, last, unit in spans if unit['kind'] == kind and first < end and last >= start]
        result = {'corpus': corpus, 'serial': serial, 'regulation_ref': regulation_ref,
                  'regulation': meta, 'body_fetched': True,
                  **law_search._text_availability(units),
                  'total_articles': sum(u['kind'] == 'article' for u in units),
                  'total_annexes': sum(u['kind'] == 'annex' for u in units),
                  'source': {'provider': '법제처 국가법령정보센터', 'url': _source_url(corpus, serial),
                             'retrieved_at': entry['retrieved_at']},
                  'license': '직접 조회한 원문입니다. 포털 문서의 이용허락을 자동 적용하거나 장부에 대리 기록하지 않습니다.',
                  'note': _CAUTION}
        if match:
            hits, count, offset = [], 0, 0
            while (position := text.find(match, offset)) >= 0:
                offset = position + 1
                unit = next((unit for first, last, unit in spans if first <= position < last), None)
                if unit is None or not unit['content'].strip():
                    continue
                count += 1
                if len(hits) < law_search.LAW_MATCH_LIMIT:
                    start, end = max(0, position - 100), min(len(text), position + len(match) + 100)
                    hits.append({'match_offset': position, 'text_offset': start, 'snippet': text[start:end],
                                 **law_search._unit_metadata(unit),
                                 'sha256': law_search._digest(text)})
            guidance = 'article·match를 비우고 일치 항목의 text_offset으로 확보한 본문을 이어 읽으세요.'
            if 'diagnosis' in result:
                guidance = result['diagnosis']['message'] + (
                    ' 검색 건수는 확보한 글에 한합니다. ' + guidance if result['text_units'] else '')
            return {**result, 'mode': 'match', 'matches': hits,
                    'search_scope': 'available_text', 'search_complete': result['text_status'] == 'available',
                    'total_matches': count if result['text_units'] else None,
                    'truncated': count > len(hits),
                    'omitted_matches': count - len(hits) if result['text_units'] else None,
                    'guidance': guidance}
        result.update(mode='text', **law_search._window(text, text_offset))
        end = text_offset + law_search.LAW_TEXT_WINDOW
        result.update(articles=index_entries('article', text_offset, end),
                      annexes=index_entries('annex', text_offset, end),
                      supplements=index_entries('supplement', text_offset, end))
        if result['next_offset'] is not None:
            result['continuation'] = {'tool': 'read_regulation', 'regulation_ref': regulation_ref,
                                      'article': article, 'text_offset': result['next_offset']}
        return result


def register_regulation_tools(mcp, api, shared):
    reader = RegulationSearch(shared)

    async def run(tool, method, *args):
        def done(result):
            if tool == 'search_regulations':
                return outcome.attach(tool, result, outcome.for_listing(result, tool=tool, kind='regulation_list'))
            return outcome.attach(tool, result, outcome.for_text_read(result, tool=tool, kind='regulation_text'),
                                  value_scope=outcome.value_scope_text(result))

        try:
            return done(await method(*args))
        except PublicApiError as exc:
            return done({'ok': False, 'diagnosis': {'cause': exc.cause, 'message': str(exc)}})
        except (httpx.HTTPError, asyncio.TimeoutError, OSError, ValueError):
            return done({'ok': False, 'diagnosis': {'cause': 'provider', 'message': '행정규칙·자치법규 조회에 실패했습니다. 인증값과 원응답은 표시하지 않습니다.'}})

    @mcp.tool()
    async def search_regulations(query: str, corpus: Literal['administrative_rule', 'ordinance'], jurisdiction: str = '', scope: str = 'title',
                                 status: str = 'current', page: int = 1, page_size: int = 20, request_id: str = '') -> dict[str, object]:
        """행정규칙(administrative_rule)·자치법규(ordinance) 목록을 검색한다. 자치법규는 시·도 이름으로 거른다. 반환된 regulation_ref로 read_regulation을 부른다."""
        return await run('search_regulations', reader.search, query, corpus, jurisdiction, scope, status, page, page_size)

    @mcp.tool()
    async def read_regulation(regulation_ref: str, article: str = '', match: str = '',
                              text_offset: int = 0, request_id: str = '') -> dict[str, object]:
        """검색의 regulation_ref로 원문·부칙·별표를 읽는다. article·match는 하나만 쓰고 긴 글은 next_offset으로 이어 읽는다. text_status=unavailable/partial은 전체/일부 글 미확보이며 검색은 확보한 글만 센다. 위임·적용은 판정하지 않는다."""
        return await run('read_regulation', reader.read, regulation_ref, article, match, text_offset)
