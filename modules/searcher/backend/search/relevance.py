"""지역 충돌을 제외하고 제목 중심의 주제 덮임으로 순위를 보정한다."""

import math
import re
from collections import defaultdict
from typing import Any

from ..core import config
from ..catalog.coverage_regions import query_region, resolve_region, sido_region

from .coverage import _FULL_REGION_NAMES, _SHORT_REGION_NAMES
from .place_names import DISTRICT_PROVINCES, SIGUNGU_STEMS, home_provinces
from .lexical_retriever import _query_word, _QUERY_STOPWORDS

_WORDS = re.compile(r"[가-힣]+|[a-zA-Z]+[0-9]*|[0-9]+[가-힣]*")
_MODIFIERS = {
    "전국", "지역", "지역별", "시도", "시군구", "행정동", "법정동",
    "내일", "다음", "주", "최근", "우리", "동네", "근처", "주말",
    "시간대", "시간대별", "월별", "연령별", "시도별", "연도별", "년도별", "연별", "일별", "분기별",
    "정보", "현황", "조회", "서비스", "목록", "위치", "주소", "설치",
    "통계", "지원", "조사", "추이", "지정", "이상", "수", "있는", "곳",
    "받을", "영업하는", "가능", "여부",
}
# 광역시의 한 글자 구 이름. 줄기가 한 글자라 시군구 줄기 목록(place_names)에는 없다.
_METRO_DISTRICTS = {"중구", "동구", "서구", "남구", "북구"}
_NON_LOCALITIES = {"인구", "가구", "지구", "연구", "도구", "입구", "출구", "복구", "기구"}
_PROVINCE_IDS = {
    "충청북도": {"충북"}, "충청남도": {"충남"}, "전라북도": {"전북"},
    "전북특별자치도": {"전북"}, "전라남도": {"전남"},
    "경상북도": {"경북"}, "경상남도": {"경남"},
    # 2026-07-01 광주광역시·전라남도가 합쳐졌다. "광주 …"·"전남 …" 질의 모두 이 기관의 범위다.
    "전남광주통합특별시": {"전남", "광주"},
}
# 질의에만 쓰는 시도 통칭(세종시·제주도). 문서 기관명은 정식 이름을 쓴다.
_QUERY_PROVINCE_ALIASES = {
    "서울시": "서울", "부산시": "부산", "대구시": "대구", "인천시": "인천", "대전시": "대전",
    "울산시": "울산", "세종시": "세종", "제주도": "제주",
}
_LOCALITY = re.compile(r"[가-힣]{1,8}(?:시|군|구)")
# 시도 약칭 뒤에 붙어 지방공기업 이름이 되는 말(부산교통공사, 서울시설공단, 제주관광공사).
_REGIONAL_ORG = (
    "(?:교통공사|공공시설관리공단|시설관리공단|도시관리공단|시설공단|도시개발공사|도시공사|개발공사|관광공사|"
    "에너지공사|환경공단|항만공사|국제공항공사|연구원)"
)
_LEGAL_PREFIX = re.compile(r"^\s*(?:재단법인|사단법인|\(재\)|\(사\)|㈜|\(주\)|주식회사)\s*")
# 시군구 이름 + (시) + 출연기관 꼬리. 이름 목록에 있는 시군구일 때만 지역으로 본다.
_LOCAL_BODY = re.compile(r"^([가-힣]{2,4}?)시?[가-힣]*(?:진흥원|연구원|재단|센터|공단|공사)$")
_LOCAL_ORG = re.compile(r"([가-힣]{2,4}?)[시군구]?(?:도시개발공사|도시공사|시설관리공단|도시관리공단|시설공단|관광진흥공단)")
_TOPIC_FIELDS = ("title", "keywords", "description", "file_profile_text")
# 제목 주제가 모든 지역을 담는다고 밝힌 말.
_COVERS_ALL_REGIONS = re.compile(r"시도별|전국|광역자치단체별|17개\s*시도")


def _topic_text(text: str) -> str:
    # 서로 다른 단어 끝·시작을 이어 새로운 주제어를 만들지 않는다.
    return re.sub(r"[^가-힣a-z0-9]+", " ", str(text or "").lower())


def _topic_field(record: dict[str, Any], field: str) -> str:
    value = str(record.get(field, ""))
    # 제목 접두 '기관명_'은 그 기관의 모든 문서에 있어 주제 일치가 아니다.
    return value.split("_", 1)[-1] if field == "title" else value


def _province(name: str) -> set[str]:
    return _PROVINCE_IDS.get(name) or {next(
        (short for short in _SHORT_REGION_NAMES if name.startswith(short)), name,
    )}


def _provinces(text: str, *, query: bool = False) -> set[str]:
    words = set(_WORDS.findall(text)) if query else set()
    found = set().union(*(
        _province(name) for name in _FULL_REGION_NAMES + _SHORT_REGION_NAMES
        if (name in words if query else re.search(
            r"(?:^|[\s_])" + name + (
                r"(?:$|[\s_]|" + _REGIONAL_ORG + ")"
                if name in _SHORT_REGION_NAMES else ""
            ), text,
        ))
    ))
    return found | {_QUERY_PROVINCE_ALIASES[word] for word in words if word in _QUERY_PROVINCE_ALIASES}


def _same_place(wanted: str, actual: str) -> bool:
    # "수원" = "수원시", 지방공기업 이름의 "화성" = "화성시".
    return wanted == actual or wanted == actual[:-1] or wanted[:-1] == actual and wanted[-1] in "시군구"


def _is_locality(word: str) -> bool:
    return bool(
        word not in _MODIFIERS | _NON_LOCALITIES
        and _LOCALITY.fullmatch(word) and not word.endswith(("인구", "가구"))
    )


# 지역 이름 뒤에 붙는 조사("목포에서", "광주의"). 뗀 말이 알려진 지역 이름일 때만 뗀다("도시에서"는 그대로다).
_PLACE_PARTICLES = ("에서는", "에서", "으로", "까지", "부터", "에는", "에", "의", "은", "는", "을", "를", "이", "가", "와", "과", "로", "도")


# 지역 이름 뒤에 붙어 시설이 되는 말("김해공항", "목포항", "부산역"). 지역과 시설 말로 나눈다.
_PLACE_FACILITIES = ("국제공항", "공항", "여객터미널", "터미널", "역", "항")


def _is_place(stem: str) -> bool:
    names = set(_FULL_REGION_NAMES + _SHORT_REGION_NAMES) | set(_QUERY_PROVINCE_ALIASES) | SIGUNGU_STEMS
    return len(stem) >= 2 and (stem in names or stem in DISTRICT_PROVINCES or stem[-1] in "시군구" and stem[:-1] in SIGUNGU_STEMS)


def _split_place(word: str) -> tuple[str, str]:
    """(조사를 뗀 지역 이름, 붙어 있던 시설 말). 지역 이름이 아니면 (word, "")다("도시에서"는 그대로다)."""
    for particle in _PLACE_PARTICLES:
        if word.endswith(particle) and _is_place(word[: -len(particle)]):
            return word[: -len(particle)], ""
    for facility in _PLACE_FACILITIES:
        if word.endswith(facility) and _is_place(word[: -len(facility)]):
            return word[: -len(facility)], facility
    return word, ""


def _place_word(word: str) -> str:
    """조사·시설 말을 뗀 지역 이름. 지역 이름이 아니면 그대로 둔다."""
    return _split_place(word)[0]


def topic_query(query: str) -> str:
    """BM25에 넘길 질의. 시도·시군구 이름은 주제 bigram이 아니라 지역 충돌 판단으로만 쓴다.

    "충주시"의 '주시'는 전주시·경주시 문서와도 맞고 '강원특별자치도'는 bigram 여섯 개가 되어 주제를 덮는다.
    '시·군·구'를 뗀 이름("통영")도 지역이다. '통영'을 남기면 '교통영향평가'와 맞는다.
    지역 단어만 있는 질의는 그대로 둔다.
    """
    region_names = set(_FULL_REGION_NAMES + _SHORT_REGION_NAMES) | set(_QUERY_PROVINCE_ALIASES) | SIGUNGU_STEMS
    kept = []
    for word in str(query or "").split():
        core, facility = _split_place(re.sub(r"[^가-힣]", "", word))
        if not core or not (core in region_names or _is_locality(core)):
            kept.append(word)
        elif facility:
            kept.append(facility)  # "김해공항"의 '공항'은 주제다.
    return " ".join(kept) or str(query or "")


def _scope_text(record: dict[str, Any]) -> str:
    """기관과 제목 접두. 제목 주제가 시도 정식 이름으로 시작하면("…_서울특별시 어린이집 정보조회") 그것도 범위다.

    주제 속 약칭("행정안전부_부산 시설 예시를 포함한 전국 통계")은 범위가 아니다.
    """
    prefix, _, subject = str(record.get("title", "")).partition("_")
    # 제목 마디 어디든("행정안전부_공유플랫폼_경기도_대형화재") 시도 정식 이름으로 시작하면 범위다.
    lead = next((name for part in subject.split("_") for name in _FULL_REGION_NAMES
                 if part.startswith(name + " ") or part == name), "")
    # 시도가 낸 구·군 자료("부산광역시_서구 어린이집 현황")는 그 구·군이 범위다. 이름 목록에 있는 것만 본다.
    head = subject.split(" ", 1)[0]
    district = head if prefix.strip() in _FULL_REGION_NAMES and (
        head in _METRO_DISTRICTS or (len(head) >= 3 and head[-1] in "구군" and head[:-1] in SIGUNGU_STEMS)) else ""
    return " ".join(part for part in (str(record.get("provider", "")), prefix, lead, district) if part)


def _localities(record: dict[str, Any]) -> set[str]:
    # 기관과 제목의 지역 접두부만 쓴다. 설명 속 예시 주소는 범위의 근거가 아니다.
    prefix = _scope_text(record)
    for name in sorted(_FULL_REGION_NAMES + _SHORT_REGION_NAMES, key=len, reverse=True):
        # 낱말 첫머리의 시도 이름만 지운다. '해운대구' 속 '대구'를 지우면 해운대구가 지역으로 읽히지 않는다.
        prefix = re.sub(rf"(?<![가-힣]){re.escape(name)}", " ", prefix)
    prefix = re.sub(_REGIONAL_ORG, " ", prefix)
    found = {
        word for word in _WORDS.findall(prefix)
        if _LOCALITY.fullmatch(word) and word not in _NON_LOCALITIES
    }
    # "화성도시공사"·"강북구도시관리공단"처럼 시군구 이름을 붙인 지방공기업. 시도로 시작하면 위에서 다뤘다.
    # 법인 형태 접두("재단법인천안과학산업진흥원")는 떼고 본다.
    provider = _LEGAL_PREFIX.sub("", str(record.get("provider", "")))
    local_org = _LOCAL_ORG.fullmatch(provider)
    if local_org and not provider.startswith(_FULL_REGION_NAMES + _SHORT_REGION_NAMES):
        found.add(local_org.group(1))
    local_body = _LOCAL_BODY.match(provider)
    if local_body and local_body.group(1) in SIGUNGU_STEMS:
        # "천안과학산업진흥원"처럼 시군구 이름으로 시작하는 지역 출연기관.
        found.add(local_body.group(1))
    return found


_REGION_HEAD = tuple(sorted(_FULL_REGION_NAMES + _SHORT_REGION_NAMES, key=len, reverse=True))
# 긴 이름이 먼저 맞도록 늘어놓는다(알려진 시·군·구 이름 목록).
_DISTRICT_HEAD = re.compile("|".join(sorted(map(re.escape, DISTRICT_PROVINCES), key=len, reverse=True)))


def path_regions(node_names: list[str]) -> tuple[set[str], set[str]]:
    """분류 경로 마디 이름이 밝힌 발행 지역: (시도 id 집합, 시군구 이름 집합).

    마디 이름 첫머리의 시도("경상남도김해시기본통계")와 그 뒤의 알려진 시·군·구 이름만 본다. 마디 가운데 낱말은 지역이 아니다.
    """
    provinces, localities = set(), set()
    for name in node_names:
        name = str(name or "").strip()
        provinces |= _provinces(name)
        # 시도 약칭으로 시작하는 시군구("광주시")는 이름 그대로 먼저 본다.
        rest = next((name[len(head):].lstrip() for head in _REGION_HEAD if name.startswith(head)), name)
        if found := _DISTRICT_HEAD.match(name) or _DISTRICT_HEAD.match(rest):
            localities.add(found.group())
    return provinces, localities


class QueryRelevance:
    """질의 하나의 지역 범위와 주제어. 채널 후보 전체를 근거로 한 번 만든다.

    주제어가 없어도 후보를 보존한다. 짧은 명사와 모든 주제어를 함께 쓴다.
    같은 문서의 두 채널 메타데이터를 읽되 원 점수와 채널 근거는 보존한다.
    """

    def __init__(self, query: str, evidence: list[dict[str, Any]]) -> None:
        known_localities = set().union(*(_localities(item) for item in evidence)) if evidence else set()
        # 후보에 그 시군구 문서가 없어도 '시·군·구'를 뗀 이름("통영")을 지역으로 읽는다.
        known_localities |= SIGUNGU_STEMS
        words = [part for word in _WORDS.findall(query) for part in _split_place(word.lower()) if part]
        # 시도도 조사·시설 말을 뗀 낱말로 본다("제주공항" → 제주).
        provinces = _provinces(" ".join(words), query=True)
        region_names = set(_FULL_REGION_NAMES + _SHORT_REGION_NAMES) | set(_QUERY_PROVINCE_ALIASES)
        localities = {
            word for word in words
            if word not in region_names and (
                _is_locality(word)
                or word not in _MODIFIERS | _NON_LOCALITIES and any(_same_place(word, local) for local in known_localities)
            )
        }
        if localities and not provinces:
            # "수원"의 상위 시도는 후보의 "경기도 수원시"처럼 명시된 조합에서 얻는다.
            provinces = set().union(*(
                _provinces(_scope_text(item))
                for item in evidence if any(
                    _same_place(wanted, actual)
                    for wanted in localities for actual in _localities(item)
                )
            ))
            # 후보에 그 시군구 문서가 없으면 이름 목록의 시도를 쓴다. 두 시도에 있는 이름(강서·고성)은 쓰지 않는다.
            if not provinces:
                homes = [home_provinces(word) for word in localities]
                if homes and all(len(home) == 1 for home in homes):
                    provinces = set().union(*(_province(name) for home in homes for name in home))
        self._provinces = provinces
        self._localities = localities
        # 질의가 지목한 지역 단어. 의도를 나눠 검색할 때 지역이 없는 절에 붙인다.
        self.region_words = list(dict.fromkeys(word for word in words if word in region_names | localities))
        self._coverage_region = query_region(self.region_words)
        self.topics = list(dict.fromkeys(
            _query_word(word).removesuffix("별") for word in words
            if word not in _MODIFIERS | _QUERY_STOPWORDS | region_names | localities and not word[0].isdigit()
        ))
        self.coverage = TopicCoverage(self.topics, evidence)

    def in_scope(self, record: dict[str, Any]) -> bool:
        """명시한 지역과 문서 기관·제목 접두의 지역이 명백히 충돌하지 않는가.

        지역 기관이 낸 「시도별·전국」 자료(제주특별자치도_시도별 실업률)는 다른 시도도 담으므로 충돌이 아니다.
        """
        # 범위 색인이 있으면 제공기관 문자열 추측으로 후보를 버리지 않는다.
        # 확인된 지역 충돌만 apply의 설정 가능한 약한 감점으로 처리한다.
        if isinstance(record.get("coverage"), dict):
            return True
        if _COVERS_ALL_REGIONS.search(str(record.get("title", "")).partition("_")[2]):
            return True
        named_provinces = _provinces(_scope_text(record))
        named_localities = _localities(record)
        if not named_provinces:
            # "여주도시공사"처럼 시군구만 밝힌 기관은 그 시군구의 시도로 본다(두 시도에 있는 이름은 보지 않는다).
            homes = [home_provinces(name) for name in named_localities]
            if homes and all(len(home) == 1 for home in homes):
                named_provinces = set().union(*(_province(next(iter(home))) for home in homes))
        conflict = bool(self._provinces and named_provinces and not self._provinces & named_provinces)
        conflict |= bool(self._localities and named_localities and not any(
            _same_place(wanted, actual)
            for wanted in self._localities for actual in named_localities
        ))
        return not conflict

    @property
    def has_region(self) -> bool:
        """질의가 시도나 시군구를 하나라도 지목했는가."""
        return bool(self._provinces or self._localities)

    def conflicts_with(self, provinces: set[str], localities: set[str]) -> bool:
        """질의가 지목한 지역과 문서가 밝힌 발행 지역(path_regions)이 서로 다른가. 어느 쪽이든 지목이 없으면 충돌이 아니다."""
        return bool(self._provinces and provinces and not self._provinces & provinces) or bool(
            self._localities and localities and not any(
                _same_place(wanted, actual) for wanted in self._localities for actual in localities))

    def _region_factor(self, record: dict[str, Any]) -> float:
        penalty = min(1.0, max(0.0, config.COVERAGE_REGION_PENALTY))
        if not penalty or not self._coverage_region:
            return 1.0
        coverage = record.get("coverage")
        region = coverage.get("region") if isinstance(coverage, dict) else None
        if not isinstance(region, dict):
            return 1.0
        target = self._coverage_region
        levels = {"sido", "sigungu", "emd", "address", "coordinate"} if target["level"] == "sido" else {
            "sigungu", "emd", "address", "coordinate"}
        if region.get("declared") == "전국" and region.get("level") in levels:
            return 1.0
        provider = region.get("provider_region")
        actual = resolve_region(provider.get("name")) if isinstance(provider, dict) else None
        if actual:
            if actual["level"] != target["level"]:
                target, actual = sido_region(target), sido_region(actual)
            if target and actual and actual["code"] != target["code"]:
                return 1.0 - penalty
        return 1.0

    def _topic_ratio(self, record: dict[str, Any]) -> float:
        return self.coverage.ratio(record)

    def apply(self, records: list[dict[str, Any]], *, fusion: str) -> list[dict[str, Any]]:
        """지역 충돌 후보를 빼고 주제 덮임으로 다시 정렬한다.

        RRF·벡터는 가산, BM25는 덮임 비율을 적용한다. 원 점수는 보존한다.
        """
        accepted = []
        for record in records:
            if not self.in_scope(record):
                continue
            if fusion == "rrf":
                bonus = 0.001
            elif fusion == "vector":
                bonus = 0.01
            else:
                score = float(record.get("score", 0.0))
                accepted.append((score * (0.2 + 0.8 * self.coverage.strength(record)) * self._region_factor(record), record))
                continue
            accepted.append(((float(record.get("score", 0.0)) + bonus * self.coverage.strength(record))
                             * self._region_factor(record), record))
        # 같은 가산 점수이면 기존 순서를 보존한다.
        accepted.sort(key=lambda entry: entry[0], reverse=True)
        return [record for _, record in accepted]


def topic_head(fields: tuple[str, ...]) -> str:
    """주제어 가중치를 셀 때 쓰는 문서의 제목·키워드 머리 문자열."""
    return f"{fields[0]}\x02{fields[1]}"


class _RecordTexts:
    """ID → [필드]를 필요할 때만 만든다. TopicCoverage._texts의 get만 흉내 낸다."""

    def __init__(self, records: dict[str, dict[str, Any]], fields) -> None:
        self._records, self._fields = records, fields

    def get(self, identity: str, default=None):
        record = self._records.get(identity)
        return default if record is None else [self._fields(record)]


class TopicCoverage:
    """제목·키워드의 드문 낱말을 중심으로 질의 전체의 덮임을 센다."""

    def __init__(self, topics: list[str], evidence: list[dict[str, Any]], *,
                 field_cache: dict[int, tuple[str, ...]] | None = None) -> None:
        self.topics = topics
        self._field_cache = field_cache if field_cache is not None else {}
        self._ratios: dict[str, float] = {}
        self._primary: dict[str, bool] = {}
        self._texts = defaultdict(list)
        for item in evidence:
            self._texts[str(item.get("api_id", ""))].append(self._cached_fields(item))
        heads = "\x00".join("\x01".join(topic_head(fields) for fields in texts) for texts in self._texts.values())
        self._set_weights(len(self._texts), heads)

    @classmethod
    def prepared(cls, topics: list[str], records: dict[str, dict[str, Any]], heads: str, *,
                 field_cache: dict[int, tuple[str, ...]]) -> "TopicCoverage":
        """ID가 겹치지 않는 근거를 미리 만든 머리 문자열(topic_head를 \\x00으로 이은 것)로 받는다.

        records는 ID → 근거 레코드다. 근거마다 필드를 다시 모으지 않아 후보가 수만 개여도 가볍다.
        """
        self = cls.__new__(cls)
        self.topics = topics
        self._field_cache = field_cache
        self._ratios, self._primary = {}, {}
        self._texts = _RecordTexts(records, self._cached_fields)
        self._set_weights(len(records), heads)
        return self

    def _set_weights(self, count: int, heads: str) -> None:
        # 문서마다 제목·키워드를 이은 머리 문자열에서 주제어가 든 문서 수를 정규식 한 번으로 센다.
        # 매치는 그 문서 끝(\x00)까지 먹으므로 한 문서는 한 번만 센다. 필드는 _topic_text로 정리돼 구분 문자가 없다.
        self.weights = []
        for topic in self.topics:
            if not topic:
                frequency = count
            elif re.search("[\x00-\x02]", topic):
                frequency = 0
            else:
                frequency = len(re.findall(re.escape(topic) + "[^\x00]*", heads))
            # 제목에 없는 출력 필드 이름은 희귀해도 주제어보다 세지 않는다.
            self.weights.append(math.log1p(count / frequency) if frequency else 0.25)
        self._weight_sum = sum(self.weights) or 1.0

    @staticmethod
    def _fields(record: dict[str, Any]) -> tuple[str, ...]:
        return tuple(_topic_text(_topic_field(record, field)) for field in _TOPIC_FIELDS)

    def _cached_fields(self, record: dict[str, Any]) -> tuple[str, ...]:
        fields = self._field_cache.get(id(record))
        return fields if fields is not None else self._fields(record)

    def ratio(self, record: dict[str, Any]) -> float:
        identity = str(record.get("api_id", ""))
        if identity in self._ratios:
            return self._ratios[identity]
        evidence = self._texts.get(identity)
        texts = evidence or [self._cached_fields(record)]
        matched = 0.0
        primary = False
        for topic, weight in zip(self.topics, self.weights):
            strength = 0.0
            for title, keywords, description, profile in texts:
                if topic in title:
                    strength = 1.0
                    primary = True
                    break
                if topic in keywords:
                    if strength < 0.75:
                        strength = 0.75
                    primary = True
                elif strength < 0.25 and topic in description:
                    strength = 0.25
                elif strength < 0.1 and topic in profile:
                    strength = 0.1
            matched += weight * strength
        ratio = matched / self._weight_sum
        # 근거에 없는 같은 ID의 다른 메타데이터에는 값을 재사용하지 않는다.
        if evidence:
            self._ratios[identity] = ratio
            self._primary[identity] = primary
        return ratio

    def strength(self, record: dict[str, Any]) -> float:
        identity = str(record.get("api_id", ""))
        ratio = self.ratio(record)
        primary = self._primary.get(identity)
        if primary is None:
            fields = self._cached_fields(record)
            primary = any(topic in text for text in fields[:2] for topic in self.topics)
        # 제목 주제가 맞고 절반 이상 덮으면 추가 낱말 수를 보상하지 않는다.
        return min(1.0, 2.0 * ratio) if primary else ratio
