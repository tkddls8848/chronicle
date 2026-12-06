import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parents[2]


def find_project_root(start: Path) -> Path:
    """``.nara-root`` 표식이 붙은 가장 가까운 디렉터리.

    입력 자신을 먼저 보고 그다음 조상들을 본다. 표식이 없으면 입력의 부모를 본다.
    다른 모듈도 같은 일을 하지만 각자 자기 것을 갖는다. 저장소 공용 라이브러리를 두면
    한 곳의 변경이 관계없는 모듈까지 멈춰 세운다.
    """
    for candidate in (start, *start.parents):
        if (candidate / ".nara-root").is_file():
            return candidate
    return start.parent

PROJECT_ROOT = find_project_root(BASE_DIR)


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name, "").strip()
    return Path(value) if value else default


# 켜면 바깥 응답에서 이용허락상 재배포가 허용되지 않은 문서의 설명 본문을 숨긴다(public_view.py). 중앙 서버만 켠다.
PUBLIC_VIEW = os.environ.get("NARA_SEARCH_PUBLIC_VIEW", "").strip() == "1"
DEFAULT_TOP_K = 5
MAX_TOP_K = 20
MAX_QUERY_LENGTH = 300
CANDIDATE_MULTIPLIER = 4
# 지역 충돌을 빼기 전에 채널마다 모으는 문서 후보 수. 뺀 뒤 채널마다 top_k*4(최대 20)개로 융합한다.
# 회귀 질의 세트에서 100은 지역 질의의 전국 문서를 깊은 순위 문서가 밀어내 recall@3이 떨어졌다.
CANDIDATE_POOL = 40
# 접속 표현으로 나뉘는 질의에서 한 기관(제공기관, 없으면 제목 접두) 문서가 결과 앞자리에 들 수 있는 수.
# 넘는 문서는 버리지 않고 뒤로 넘긴다.
FAMILY_CAP = 3
RRF_K = 60
MODEL_MAX_SEQ_LENGTH = int(os.environ.get("NARA_SEARCH_MODEL_MAX_SEQ_LENGTH", "256"))
VECTOR_MIN_SCORE = float(os.environ.get("NARA_SEARCH_VECTOR_MIN_SCORE", "0.42"))
VECTOR_OVERSAMPLE = int(os.environ.get("NARA_SEARCH_VECTOR_OVERSAMPLE", "12"))
VECTOR_CHUNK_MAX_CHARS = int(os.environ.get("NARA_SEARCH_VECTOR_CHUNK_MAX_CHARS", "650"))
VECTOR_MAX_CHUNKS_PER_DOCUMENT = int(
    os.environ.get("NARA_SEARCH_VECTOR_MAX_CHUNKS_PER_DOCUMENT", "12")
)
VECTOR_RRF_WEIGHT = float(os.environ.get("NARA_SEARCH_VECTOR_RRF_WEIGHT", "0.9"))
LEXICAL_RRF_WEIGHT = float(os.environ.get("NARA_SEARCH_LEXICAL_RRF_WEIGHT", "1.1"))
# 커버리지 prior: 전국 단위 기관 문서에 더하는 RRF 가산점. RRF 상위 구간의 인접
# 순위 간격이 약 0.0003이라 이 값은 열 순위 남짓을 밀어 올린다. 관측된 실패
# (지방공기업 0.03125 vs 전국 기관 0.02930)를 뒤집으려면 최소 0.002가 필요하고,
# 여유를 둬 0.004로 잡았다. 0으로 두면 기능이 꺼진다.
COVERAGE_PRIOR_BONUS = float(os.environ.get("NARA_SEARCH_COVERAGE_PRIOR_BONUS", "0.004"))
EMBEDDING_BATCH_SIZE = 64

# BM25 표준 파라미터와 BM25F 근사 필드 반복 가중치.
BM25_K1 = 1.2
BM25_B = 0.75
BM25_FIELDS_WEIGHT = float(os.environ.get("NARA_SEARCH_BM25_FIELDS_WEIGHT", "0"))
BM25_QUESTIONS_WEIGHT = float(os.environ.get("NARA_SEARCH_BM25_QUESTIONS_WEIGHT", "1.0"))
DOC2QUERY_GENERATION = os.environ.get("NARA_SEARCH_DOC2QUERY_GENERATION", "").strip()
# 지역이 명시된 질의에서 행정 위계상 다른 지역 제공기관 자료의 순위 점수 비율 감점. 0이면 끈다.
COVERAGE_REGION_PENALTY = float(os.environ.get("NARA_SEARCH_COVERAGE_REGION_PENALTY", "0.3"))
BM25_FIELD_WEIGHTS = (
    ("title", 3),
    ("keywords", 2),
    ("category", 1),
    ("provider", 1),
    ("description", 1),
    # 조회 조건 한 줄(예: "지역 시군구 코드(5자리) / 기간 월별"). "구별 월별 거래" 같은 질의가 닿게 한다.
    ("conditions", 1),
    ("file_profile_text", 1),
    ("fields", BM25_FIELDS_WEIGHT),
    ("questions", BM25_QUESTIONS_WEIGHT),
)

# ── 활성 런타임 경로 ─────────────────────────────────────────────────────────
# 검색 파이프라인(index_builder + faiss_retriever)이 실제로 사용하는 경로.

# 문서 JSON 데이터 — 저장소 공통 루트 api_storage 아래 문서 유형별 폴더
# ({api_id}.json 평면, crawler가 생산). 여섯 유형 모두 crawler가 소유한 같은
# api_spec을 가지므로 Search는 유형을 가리지 않고 같은 코드로 읽는다. 명세가 없는
# 문서(api_spec null)도 메타데이터로 색인·검색한다.
# 폴더 이름이 service_id의 source다(예: "openapi_link:15001668", "fileData_csv:15000593").
# 데이터 루트. 기본은 저장소의 `api_storage`이고 `NARA_DATA_ROOT`로 저장소 밖에 둘 수 있다. 아래 기본값이 모두 이 아래다.
DATA_ROOT = _env_path("NARA_DATA_ROOT", PROJECT_ROOT / "api_storage")
APIDATA_ROOT = _env_path("NARA_SEARCH_APIDATA_ROOT", DATA_ROOT)
# 파일데이터는 포털이 오픈API로 자동변환한 것(fileData_api)과 파일로만 받는 것(fileData_csv)
# 두 폴더로 나뉜다. 둘 다 파일데이터로 다룰 곳(파일 프로파일 등)은 이 묶음 하나만 본다.
FILE_DATA_SOURCES = ("fileData_api", "fileData_csv")
API_SOURCES = ("openapi_new", "openapi_old", "openapi_link", "standard", *FILE_DATA_SOURCES)

# FAISS 인덱스 (POST /build 출력)
STORAGE_DIR = _env_path("NARA_SEARCH_STORAGE_DIR", DATA_ROOT / "search" / "index")
FAISS_INDEX_PATH = STORAGE_DIR / "faiss.index"
STORAGE_META_PATH = STORAGE_DIR / "metadata.sqlite3"
BUILD_MANIFEST_PATH = STORAGE_DIR / "build_manifest.json"
DETAIL_LIST_SOURCE_DIR = _env_path("NARA_SEARCH_DETAIL_LIST_SOURCE_DIR", APIDATA_ROOT / "detail_lists")
DETAIL_LIST_STORAGE_DIR = _env_path("NARA_SEARCH_DETAIL_LIST_STORAGE_DIR", STORAGE_DIR / "detail_lists")
# R11 p7-caps-eval.md: 8·10칸의 증가가 채택 기준에 못 미쳐 5를 유지한다.
DETAIL_LIST_RESULT_LIMIT = 5

# 로컬 임베딩 모델
LOCAL_MODEL_PATH = str(_env_path("NARA_SEARCH_MODEL_DIR", DATA_ROOT / "search" / "models" / "ko-sroberta-multitask"))
HF_MODEL_ID = "jhgan/ko-sroberta-multitask"
HF_MODEL_REVISION = "8fca7c9c98c26599be0e14b9916b11a756a26f19"
REQUIRED_MODEL_FILES = (
    "config.json",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.txt",
    "onnx/model.onnx",
)

# ── 카탈로그 산출물 경로 (선택) ──────────────────────────────────────────────
# nara_crawler 계획의 Stage 레이아웃(01_raw → 02_catalog → 03_semantic → 04_output)을
# 따르는 오프라인 입력 경로. 런타임은 index/catalog.sqlite3만 읽고, 없으면 빈 상태로 기동해
# 상세조회는 평면 apidata fallback을 사용한다.
DATA_DIR = _env_path("NARA_SEARCH_DATA_DIR", DATA_ROOT / "search" / "data")
CATALOG_DIR = DATA_DIR / "02_catalog"      # services/documents/endpoints/fields.jsonl
SEMANTIC_DIR = DATA_DIR / "03_semantic"    # service_tags/field_mappings/concepts.jsonl
SERVING_DIR = DATA_DIR / "04_output"       # retrieval_chunks/api_tool_specs/recommender_catalog.jsonl
MINIMAL_DIR = DATA_DIR / "minimal"
MINIMAL_DOCS_PATH = MINIMAL_DIR / "documents.jsonl"


def ensure_local_model() -> str:
    """ONNX graph와 tokenizer 자산을 보장하고 로컬 모델 경로를 반환한다."""
    p = Path(LOCAL_MODEL_PATH)
    if all((p / relative).is_file() for relative in REQUIRED_MODEL_FILES):
        return LOCAL_MODEL_PATH
    print(f"[config] 모델 다운로드 시작: {HF_MODEL_ID} → {LOCAL_MODEL_PATH}")
    p.mkdir(parents=True, exist_ok=True)
    from huggingface_hub import snapshot_download

    snapshot_download(
        repo_id=HF_MODEL_ID,
        revision=HF_MODEL_REVISION,
        local_dir=LOCAL_MODEL_PATH,
        allow_patterns=list(REQUIRED_MODEL_FILES),
    )
    missing = [relative for relative in REQUIRED_MODEL_FILES if not (p / relative).is_file()]
    if missing:
        raise FileNotFoundError(
            "다운로드 후에도 ONNX 모델 자산이 없습니다: " + ", ".join(missing)
        )
    print(f"[config] 모델 다운로드 완료")
    return LOCAL_MODEL_PATH
