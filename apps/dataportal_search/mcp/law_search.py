"""공식 시행일 법령 검색. 포털의 호출 명세·색인과 독립된 조회 도구."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import OrderedDict
from datetime import datetime, timezone
from urllib.parse import urlencode, quote, unquote
from xml.etree.ElementTree import tostring

import httpx
from defusedxml import ElementTree

from ..config import (LAW_SEARCH_URL, LAW_SEARCH_MAX_BYTES, LAW_SERVICE_URL, LAW_BODY_MAX_BYTES,
                      LAW_BODY_CACHE_ENTRIES, LAW_BODY_CACHE_MAX_BYTES, LAW_BODY_CACHE_TTL_SECONDS)
from . import outcome
from .publicapi.models import PublicApiError
from .publicapi.service_key import resolve_agency_key
from .publicapi.transport import _HttpReader


LAW_TEXT_WINDOW = 4000
LAW_MATCH_LIMIT = 40
_LAW_CAUTION = ('현행 여부와 조문·시행일·예외를 확인하기 전 법적 결론을 내리지 마세요. '
                '현행 구분과 과거 사건에 적용되는 법령을 자동 판정하지 않습니다.')
_OC_PAIR = re.compile(r'([?&](?:amp;|#38;|#x26;)?)([^=&\s"\'<>#]+)=([^&\s"\'<>#]*)', re.I)
_ENCODED_URL = re.compile(r'(?:https?%3a%2f%2f|%3f)[^\s<>"\'\\]+', re.I)


def _credential():
    credential = resolve_agency_key('www.law.go.kr', 'OC')
    if not credential:
        raise PublicApiError(
            '법제처 OC가 없습니다. apps 폴더의 터미널에서 '
            'python -m dataportal_search.mcp.key set --host www.law.go.kr --parameter OC 로 저장하세요. '
            'data.go.kr 키와 다르며 대화에 값을 넣지 마세요.', cause='agency_key')
    return credential


def _xml(raw):
    try:
        return ElementTree.fromstring(raw)
    except Exception as exc:
        raise PublicApiError('법령 본문 XML 계약과 다른 응답입니다. 인증·점검·형식 변경 여부를 확인하세요.', cause='provider') from exc


def _safe(value, credential=''):
    if credential:
        for secret in (credential, quote(credential, safe='')):
            value = value.replace(secret, '[redacted]')
    def pair(match):
        return match[1] + match[2] + '=[redacted]' if unquote(match[2]).lower() == 'oc' else match[0]

    def encoded(match):
        raw = match[0]
        decoded = unquote(raw)
        safe = _OC_PAIR.sub(pair, decoded)
        return quote(safe, safe='') if safe != decoded else raw

    # 긴 표의 낱말을 반복 검사하지 않고 쿼리 구분자에서만 인증값을 찾는다.
    return _OC_PAIR.sub(pair, _ENCODED_URL.sub(encoded, value))


def _number(value):
    if value == '0':
        return '000000'
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,3}(?:의[1-9][0-9]?)?', value):
        raise PublicApiError('조문·별표 번호는 42 또는 2의2 같은 형식입니다(조 1~9999, 가지 1~99). 번호 없는 단위는 0입니다.', cause='request')
    main, _, branch = value.partition('의')
    return f'{int(main):04d}{int(branch or 0):02d}'


def _stored_number(node, prefix, *, allow_zero=False):
    main = node.findtext(prefix + '번호') or ''
    branch = node.findtext(prefix + '가지번호') or '0'
    if (not re.fullmatch(r'[0-9]{1,4}', main) or not re.fullmatch(r'[0-9]{1,2}', branch) or
            (int(main) == 0 and (not allow_zero or int(branch) != 0))):
        raise ValueError('invalid number')
    return str(int(main)) + (f'의{int(branch)}' if int(branch) else '')


def _stored_unit(node, prefix, kind, effective_date, content, *, allow_zero=False):
    try:
        number = _stored_number(node, prefix, allow_zero=allow_zero)
    except ValueError:
        # 번호를 결속하지 못한 단위만 F2 미확보로 남긴다.
        number, content = node.findtext(prefix + '번호') or '', ''
    return {'kind': _safe(kind), 'number': _safe(number),
            'title': _safe((node.findtext(prefix + '제목') or '').strip()),
            'effective_date': (node.findtext(prefix + '시행일자') or effective_date).strip(),
            'content': _safe(content)}


def _body(raw):
    root = _xml(raw)
    basic = root.find('기본정보')
    if root.tag != '법령' or basic is None or not (basic.findtext('법령명_한글') or '').strip():
        raise PublicApiError('법령 본문 XML 계약과 다른 응답입니다. 인증·점검·형식 변경 여부를 확인하세요.', cause='provider')
    law = {key: _safe((basic.findtext(tag) or '').strip()) for key, tag in (
        ('name', '법령명_한글'), ('kind', '법종구분'), ('ministry', '소관부처'),
        ('promulgation_date', '공포일자'), ('effective_date', '시행일자'))}
    units = []
    articles = root.findall('조문/조문단위')
    has_articles = any(node.findtext('조문여부') == '조문' for node in articles)
    for node in articles:
        prologue = not has_articles and node.findtext('조문여부') == '전문'
        # 조문이 있는 법령의 편·장·절 머리말은 본문 단위로 만들지 않는다.
        if node.findtext('조문여부') != '조문' and not prologue:
            continue
        content = '\n'.join((item.text or '').strip() for item in node.iter()
                            if item.tag in ('조문내용', '항내용', '호내용', '목내용') and (item.text or '').strip())
        if prologue and not content:
            continue
        units.append(_stored_unit(node, '조문', 'article', law['effective_date'], content, allow_zero=prologue))
    for node in root.findall('별표/별표단위'):
        units.append(_stored_unit(node, '별표', node.findtext('별표구분') or '', law['effective_date'],
                                  node.findtext('별표내용') or '', allow_zero=True))
    return law, units


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _unit_metadata(unit):
    return {**{key: value for key, value in unit.items() if key != 'content'},
            'text_available': bool(unit['content'].strip())}


def _text_availability(units):
    missing = [_unit_metadata(unit) for unit in units if not unit['content'].strip()]
    readable = len(units) - len(missing)
    status = 'unavailable' if not readable else ('partial' if missing else 'available')
    result = {'ok': readable > 0, 'metadata_fetched': True, 'text_status': status,
              'total_units': len(units), 'text_units': readable, 'unavailable_units': missing}
    if status != 'available':
        result['diagnosis'] = {
            'cause': 'no_text' if status == 'unavailable' else 'partial_text',
            'message': '메타데이터는 수신했지만 ' + ('전체' if not readable else '일부 단위의') +
                       ' 글 본문을 확보하지 못했습니다. 본문 부재·형식 미지원 여부는 미확인입니다. 공식 원문을 확인하세요.'}
    return result


def _window(text, offset):
    if offset > len(text):
        raise PublicApiError('text_offset이 전체 글 길이를 넘었습니다.', cause='request')
    end = min(len(text), offset + LAW_TEXT_WINDOW)
    return {'content': text[offset:end], 'text_offset': offset, 'total_chars': len(text),
            'next_offset': end if end < len(text) else None, 'remaining_chars': len(text) - end,
            'sha256': _digest(text), 'truncated': end < len(text)}


def _too_large():
    return PublicApiError('법령 본문 크기 상한을 넘었습니다. article에 조문 번호(예: 42 또는 2의2)를 지정하세요. '
                          '별표·전체 낱말 검색은 이 크기에서 지원하지 않습니다.', cause='too_large')


class _RedactLawOC(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        if 'www.law.go.kr/DRF/' in message:
            message = re.sub(r'([?&]OC=)[^&\s"\']+', r'\1[redacted]', message, flags=re.I)
        record.msg, record.args = message, ()
        return True


logging.getLogger('httpx').addFilter(_RedactLawOC())


class LawSearch:
    def __init__(self):
        self.window = []
        self.bodies = OrderedDict()

    async def fetch(self, params, *, body=False):
        credential = _credential()
        url = LAW_SERVICE_URL if body else LAW_SEARCH_URL
        max_bytes = LAW_BODY_MAX_BYTES if body else LAW_SEARCH_MAX_BYTES
        now = time.monotonic()
        self.window = [stamp for stamp in self.window if now - stamp < 60]
        if len(self.window) >= 30:
            raise PublicApiError('법령 검색의 분당 30회 한도입니다.', cause='limit')
        self.window.append(now)
        await _HttpReader._require_public_host(self, url)
        async with httpx.AsyncClient(timeout=20, trust_env=False, follow_redirects=False) as client:
            async with client.stream('GET', url, params={**params, 'OC': credential}) as response:
                # 인증값을 리다이렉트 대상이나 오류 메시지에 전달하지 않는다.
                if response.is_redirect:
                    raise PublicApiError('법령 API가 다른 주소로 이동시켰습니다. 점검·주소 변경 여부를 확인하세요.', cause='provider')
                if response.status_code in (401, 403):
                    raise PublicApiError('법제처 인증이 거절됐습니다. OC와 이용신청 상태를 확인하세요.', cause='agency_key')
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > max_bytes:
                        if body:
                            raise _too_large()
                        raise PublicApiError('법령 검색 응답 크기 상한을 넘었습니다.', cause='too_large')
                    data.extend(chunk)
        if body:
            # 엔티티로 감싼 OC도 XML 해제 뒤 가린다. 캐시에는 가린 XML만 남긴다.
            root = _xml(bytes(data))
            for node in root.iter():
                if node.text:
                    node.text = _safe(node.text, credential)
                if node.tail:
                    node.tail = _safe(node.tail, credential)
                node.attrib = {key: _safe(value, credential) for key, value in node.attrib.items()}
            return tostring(root, encoding='unicode')
        # 기관이 인증값을 되돌려주더라도 클라이언트에 노출하지 않는다.
        text = bytes(data).decode('utf-8-sig')
        for value in (credential, quote(credential, safe='')):
            text = text.replace(value, '[redacted]')
        return text

    async def search(self, query, scope='title', status='current', page=1, page_size=20):
        query = query.strip()
        if not query or len(query) > 200 or any(ord(c) < 32 for c in query):
            raise PublicApiError('검색어는 제어문자 없는 1~200자입니다.', cause='request')
        if scope not in ('title', 'body') or status not in ('current', 'future', 'history'):
            raise PublicApiError('scope는 title/body, status는 current/future/history입니다.', cause='request')
        if not 1 <= page <= 1000 or not 1 <= page_size <= 100:
            raise PublicApiError('page는 1~1000, page_size는 1~100입니다.', cause='request')
        params = {'target': 'eflaw', 'type': 'XML', 'query': query,
                  'search': '1' if scope == 'title' else '2',
                  'nw': {'current': '3', 'future': '2', 'history': '1'}[status],
                  'page': str(page), 'display': str(page_size)}
        raw = await self.fetch(params)
        try:
            root = ElementTree.fromstring(raw)
            total_text = root.findtext('totalCnt')
            if total_text is None or not total_text.strip().isdigit():
                raise ValueError('not a search response')
            total = int(total_text)
            rows = []
            for law in root.findall('law'):
                row = {key: (law.findtext(key) or '').strip() for key in (
                    '법령일련번호', '법령ID', '법령명한글', '법령구분명', '소관부처명',
                    '공포일자', '공포번호', '시행일자', '현행연혁코드')}
                serial = row['법령일련번호']
                if not re.fullmatch(r'\d{1,12}', serial) or not row['법령명한글']:
                    raise ValueError('invalid law result')
                row['source_url'] = 'https://www.law.go.kr/LSW/lsInfoP.do?' + urlencode({'lsiSeq': serial})
                rows.append(row)
            if total and not rows and (page - 1) * page_size < total:
                raise ValueError('missing rows')
        except Exception as exc:
            raise PublicApiError('법령 검색 XML 계약과 다른 응답입니다. 인증·점검·형식 변경 여부를 확인하세요. 빈 검색 결과로 취급하지 않습니다.', cause='provider') from exc
        return {'ok': True, 'query': query, 'scope': scope, 'status_filter': status,
                'total': total, 'page': page, 'rows': rows,
                'next_page': page + 1 if rows and page * page_size < total else None,
                'source': {'provider': '법제처 국가법령정보센터', 'retrieved_at': datetime.now(timezone.utc).isoformat()},
                'body_fetched': False,
                'license': '직접 조회한 법령 검색 결과입니다. 공공데이터포털 문서의 이용허락을 자동 적용하지 않습니다.',
                'note': '본문 검색도 반환값은 법령 목록이며 법령일련번호로 read_law에서 조문·별표 본문을 읽습니다. 원문 조문·시행일·예외를 확인하기 전 법적 결론을 내리지 마세요. '
                        '현재 필터는 법령 API의 현행 구분이며 과거 사건에 적용되는 법령을 자동 판정하지 않습니다.'}

    def _prune_bodies(self):
        now = time.monotonic()
        for key, entry in list(self.bodies.items()):
            if now - entry['stored_at'] >= LAW_BODY_CACHE_TTL_SECONDS:
                del self.bodies[key]
        while (len(self.bodies) > LAW_BODY_CACHE_ENTRIES or
               sum(entry['bytes'] for entry in self.bodies.values()) > LAW_BODY_CACHE_MAX_BYTES):
            self.bodies.popitem(last=False)

    async def _get_body(self, serial, date, jo=''):
        self._prune_bodies()
        key = (serial, date, jo)
        if key in self.bodies:
            self.bodies.move_to_end(key)
            entry = self.bodies[key]
            if entry['raw'] is None:
                raise _too_large()
            return entry
        params = {'target': 'eflaw', 'type': 'XML', 'MST': serial}
        if date:
            params['efYd'] = date
        if jo:
            params['JO'] = jo
        try:
            raw = (await self.fetch(params, body=True)).encode('utf-8')
            _body(raw)  # 점검·잘못된 XML은 보관하지 않는다.
        except PublicApiError as exc:
            if exc.cause == 'too_large':
                # 큰 법령의 전체 수신을 반복하지 않고 JO로 이어 간다.
                self.bodies[key] = {'raw': None, 'bytes': 0, 'stored_at': time.monotonic()}
                self._prune_bodies()
            raise
        entry = {'raw': raw, 'bytes': len(raw), 'stored_at': time.monotonic(),
                 'retrieved_at': datetime.now(timezone.utc).isoformat()}
        self.bodies[key] = entry
        self._prune_bodies()
        return entry

    async def read(self, law_serial, effective_date='', article='', annex='', annex_kind='별표', match='', text_offset=0):
        if not isinstance(law_serial, str) or not re.fullmatch(r'[0-9]{1,12}', law_serial):
            raise PublicApiError('law_serial은 법령일련번호의 숫자 1~12자리입니다.', cause='request')
        if not isinstance(effective_date, str) or (effective_date and not re.fullmatch(r'[0-9]{8}', effective_date)):
            raise PublicApiError('effective_date는 YYYYMMDD 형식입니다.', cause='request')
        if effective_date:
            try:
                datetime.strptime(effective_date, '%Y%m%d')
            except ValueError as exc:
                raise PublicApiError('effective_date는 실제 날짜여야 합니다.', cause='request') from exc
        if not all(isinstance(value, str) for value in (article, annex, annex_kind, match)):
            raise PublicApiError('article·annex·annex_kind·match는 문자열입니다.', cause='request')
        if sum(bool(value) for value in (article, annex, match)) > 1:
            raise PublicApiError('article·annex·match 중 하나만 지정하세요.', cause='request')
        if not annex_kind.strip() or len(annex_kind) > 200 or any(ord(c) < 32 for c in annex_kind):
            raise PublicApiError('annex_kind는 차례의 별표 구분 그대로, 제어문자 없는 1~200자입니다.', cause='request')
        jo = _number(article) if article else ''
        if annex:
            _number(annex)
        if len(match) > 200 or (match and (not match.strip() or any(ord(c) < 32 for c in match))):
            raise PublicApiError('match는 제어문자 없는 낱말 1~200자입니다.', cause='request')
        if type(text_offset) is not int or text_offset < 0 or (match and text_offset):
            raise PublicApiError('text_offset은 0 이상의 글 위치이며 match에는 0만 씁니다.', cause='request')
        _credential()  # 캐시도 local에 등록한 OC가 있을 때만 읽는다.
        body_scope = 'full'
        try:
            entry = await self._get_body(law_serial, effective_date)
        except PublicApiError as exc:
            if exc.cause != 'too_large' or not article or article == '0':
                raise
            entry = await self._get_body(law_serial, effective_date, jo)
            body_scope = 'article'
        law, units = _body(entry['raw'])
        selected = None
        if article or annex:
            kind, number = ('article', article) if article else (annex_kind, annex)
            selected = next((item for item in units if item['kind'] == kind and item['number'] == number), None)
            if selected is None and units:
                raise PublicApiError('요청한 조문·별표가 이 법령 본문에 없습니다. 차례에서 번호·구분을 확인하세요.', cause='not_found')
        result = {'law_serial': law_serial, 'law': law, 'body_fetched': True, 'body_scope': body_scope,
                  **_text_availability([selected] if selected is not None else units),
                  'source': {'provider': '법제처 국가법령정보센터',
                             'url': 'https://www.law.go.kr/LSW/lsInfoP.do?' + urlencode(
                                 {'lsiSeq': law_serial, **({'efYd': effective_date} if effective_date else {})}),
                             'retrieved_at': entry['retrieved_at']},
                  'license': '직접 조회한 법령 본문입니다. 공공데이터포털 문서의 이용허락을 자동 적용하지 않습니다.',
                  'note': _LAW_CAUTION}
        if match:
            matches, total = [], 0
            for unit in units:
                text, offset = unit['content'], 0
                digest = None
                while (position := text.find(match, offset)) >= 0:
                    total += 1
                    if len(matches) < LAW_MATCH_LIMIT:
                        start, end = max(0, position - 100), min(len(text), position + len(match) + 100)
                        digest = digest or _digest(text)
                        matches.append({**_unit_metadata(unit),
                                        'snippet': text[start:end], 'match_offset': position,
                                        'text_offset': start, 'next_offset': end if end < len(text) else None,
                                        'total_chars': len(text), 'sha256': digest})
                    offset = position + 1
            guidance = ('일치 위치의 article 또는 annex·annex_kind와 text_offset으로 본문을 읽으세요. '
                        '상한 뒤 일치가 생략되면 차례의 각 조문·별표를 이어 읽으세요.')
            if 'diagnosis' in result:
                guidance = result['diagnosis']['message'] + (
                    ' 검색 건수는 확보한 글에 한합니다. ' + guidance if result['text_units'] else '')
            return {**result, 'mode': 'match', 'match': match,
                    'search_scope': 'available_text', 'search_complete': result['text_status'] == 'available',
                    'total_matches': total if result['text_units'] else None, 'matches': matches,
                    'truncated': total > len(matches),
                    'omitted_matches': total - len(matches) if result['text_units'] else None,
                    'guidance': guidance}
        if article or annex:
            if selected is not None:
                result.update(_unit_metadata(selected))
            result.update(mode='text', **_window(selected['content'] if selected is not None else '', text_offset))
        else:
            text, spans = '', []
            for unit in units:
                line = (f"제{unit['number']}조" if unit['kind'] == 'article' else f"{unit['kind']} {unit['number']}")
                if unit['number'] == '0':
                    line = '전문' if unit['kind'] == 'article' else f"{unit['kind']} (번호 없음)"
                # 가지 조문의 표기는 제2조의2다.
                if unit['kind'] == 'article' and '의' in unit['number']:
                    main, branch = unit['number'].split('의', 1)
                    line = f'제{main}조의{branch}'
                line += f" {unit['title']} (시행 {unit['effective_date']})\n"
                spans.append((len(text), len(text) + len(line), unit))
                text += line
            result.update(mode='toc', **_window(text, text_offset))
            visible = [_unit_metadata(unit) for start, end, unit in spans
                       if start < text_offset + LAW_TEXT_WINDOW and end > text_offset]
            result.update(articles=[item for item in visible if item['kind'] == 'article'],
                          annexes=[item for item in visible if item['kind'] != 'article'],
                          total_articles=sum(item['kind'] == 'article' for item in units),
                          total_annexes=sum(item['kind'] != 'article' for item in units))
        if result['next_offset'] is not None:
            result['continuation'] = {'tool': 'read_law', 'law_serial': law_serial,
                                      'effective_date': effective_date, 'text_offset': result['next_offset'],
                                      **({'article': article} if article else {}),
                                      **({'annex': annex, 'annex_kind': annex_kind} if annex else {})}
        return result


def register_law_search_tool(mcp, api):
    reader = LawSearch()

    @mcp.tool()
    async def search_laws(query: str, scope: str = 'title', status: str = 'current',
                          page: int = 1, page_size: int = 20) -> dict[str, object]:
        """국가법령정보센터 법령 목록을 직접 검색한다(법제처 OC 필요).
        scope=title은 법령명, body는 본문 검색. status=current/future/history로 현행/시행예정/연혁을 구분한다.
        법률·시행령·시행규칙 후보의 식별자·공포일·시행일·원문 링크를 반환한다. next_page로 이어 읽는다.
        목록의 법령일련번호로 read_law에서 조문·별표 본문을 읽는다. 판례·행정규칙·자치법규 검색은 지원하지 않는다.
        공공데이터포털 문서 검색 실패 시 법령명 또는 핵심 행위로 전환한다. 키·URL 인자는 받지 않는다.
        """
        def done(result):
            return outcome.attach('search_laws', result, outcome.for_listing(result, tool='search_laws', kind='law_list'))

        try:
            return done(await reader.search(query, scope, status, page, page_size))
        except PublicApiError as exc:
            return done({'ok': False, 'diagnosis': {'cause': exc.cause, 'message': str(exc)}})
        except (httpx.HTTPError, asyncio.TimeoutError, OSError, ValueError):
            return done({'ok': False, 'diagnosis': {'cause': 'provider', 'message': '법령 검색에 실패했습니다. 인증값과 원응답은 표시하지 않습니다.'}})

    @mcp.tool()
    async def read_law(law_serial: str, effective_date: str = '', article: str = '', annex: str = '',
                       annex_kind: str = '별표', match: str = '', text_offset: int = 0) -> dict[str, object]:
        """법령일련번호로 조문·별표·서식 본문을 읽는다(법제처 OC 필요).
        search_laws의 법령일련번호와 시행일자를 law_serial·effective_date(YYYYMMDD)에 그대로 쓴다.
        선택 인자 없으면 차례, match는 전체 조문·별표 글에서 모든 일치 위치를 찾아 최대 40곳과 전체 건수를 낸다.
        article='42'/'2의2' 또는 annex='1의2'로 본문을 고른다. annex_kind는 차례의 원문 구분을 그대로 쓴다.
        번호 없는 별표는 annex='0', 조문 없는 법령의 전문 본문은 차례의 번호로 읽는다.
        긴 글·차례는 next_offset을 text_offset에 넣고 같은 sha256으로 이어 읽는다.
        text_status=unavailable/partial은 전체/일부 글 미확보다. 단위 파싱 실패도 unavailable_units에 남긴다.
        검색은 확보한 글만 대상으로 하며 정상 전체 0건과 구별한다.
        article·annex·match는 하나만 지정한다. 현행·과거 적용 여부는 자동 판정하지 않으며 키·주소는 받지 않는다.
        """
        def done(result):
            return outcome.attach('read_law', result, outcome.for_text_read(result, tool='read_law', kind='law_text'),
                                  value_scope=outcome.value_scope_text(result))

        try:
            return done(await reader.read(law_serial, effective_date, article, annex, annex_kind, match, text_offset))
        except PublicApiError as exc:
            return done({'ok': False, 'diagnosis': {'cause': exc.cause, 'message': str(exc)}})
        except (httpx.HTTPError, asyncio.TimeoutError, OSError, ValueError):
            return done({'ok': False, 'diagnosis': {'cause': 'provider', 'message': '법령 본문 조회에 실패했습니다. 인증값과 원응답은 표시하지 않습니다.'}})

    return reader
