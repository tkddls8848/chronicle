"""공공 API 조회 결과의 행·본문 표시 창과 응답 축약."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any, TYPE_CHECKING

from . import outcome
from .call_diagnostics import KST, REGISTRATION_ERROR, diagnose
from .doc_types import page_url
from .file_projection import FILE_CELL_LIMIT, FILE_ROWS_LIMIT, TEXT_CHARS_LIMIT, _cut
from .publicapi.selection import _loose

if TYPE_CHECKING:
    from .publicapi.spec import OperationInfo


# 수신 상한과 별개인 표시 예산. 행·요약·그룹·진단을 합친 UTF-8 JSON 크기다.
MAX_PREVIEW = 6000
MAX_CALL_BYTES = 24 * 1024
# 등록 경계(tool_tracking)가 응답에 summary.progress를 얹는다. 최악의 크기(들여쓰기 JSON)만큼 미리 비워 둬서
# 최종 응답이 MAX_CALL_BYTES를 넘지 않게 한다.
PROGRESS_RESERVE_BYTES = 640


def _limit() -> int:
    return MAX_CALL_BYTES - PROGRESS_RESERVE_BYTES


def _serialized(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, default=str, indent=2).encode("utf-8")


def _row_window(summary: dict, source_rows: list[dict], offset: int, count: int) -> None:
    end = offset + count
    summary.update(returned_rows=count, selected_rows=len(source_rows), row_offset=offset,
                   next_row_offset=end if end < len(source_rows) else None,
                   result_sha256=result_sha256(source_rows))


def result_sha256(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def selected_rows(result: Any) -> list[dict]:
    """표시와 내보내기가 함께 쓰는 축약 전 선택. 없는 표시 열만 제외한다."""
    rows = [row for row in getattr(result, "rows", []) if isinstance(row, dict)]
    unknown = set((result.summary or {}).get("unknown_fields") or [])
    if unknown:
        rows = [{name: value for name, value in row.items() if name not in unknown} for row in rows]
        rows = [row for row in rows if row]
    return rows


def _display_failure(projected: dict) -> dict:
    # 요약만으로 넘거나 한 행도 담을 수 없으면 빈 성공으로 위장하지 않는다.
    failed = {**projected, "ok": False, "data_status": "failed", "rows": [], "truncated": True,
              "error": "표시 예산 안에 조회 결과를 담을 수 없습니다.",
              "summary": {**projected["summary"], "returned_rows": 0},
              "diagnosis": {"cause": "display_budget", "message": "한 행 또는 요약이 표시 예산을 넘었습니다.",
                            "next": "fields로 열을 줄이고 match로 범위를 좁히세요. 긴 본문은 한 행·한 필드의 text_offset으로 읽으세요."}}
    summary = failed["summary"]
    if projected.get("diagnosis"):
        summary["source_diagnosis"] = projected["diagnosis"]
    if projected.get("error"):
        summary["source_error"] = projected["error"]
    if "row_offset" in summary:
        summary["next_row_offset"] = summary["row_offset"]
    # 수신 범위·단위·실패 정보는 가능한 한 보존한다. 넘는 항목은 원문 해시와 생략 사실을 명시한다.
    # 공통 판정은 줄이지 않는다(마지막에 최종 응답으로 다시 만든다).
    candidates = sorted((key for key in summary if key != "outcome"), key=lambda key: len(_serialized(summary[key])), reverse=True)
    for key in candidates:
        if len(_serialized(failed)) <= _limit():
            break
        encoded = _serialized(summary[key])
        if len(encoded) > 512:
            summary[key] = {"display_omitted": True, "bytes": len(encoded),
                            "sha256": hashlib.sha256(encoded).hexdigest()}
    for key in ("preview", "registration"):
        if len(_serialized(failed)) > _limit():
            failed.pop(key, None)
    if len(_serialized(failed)) > _limit():
        encoded = _serialized(summary)
        failed["summary"] = {"returned_rows": 0, "display_omitted": True,
                             "sha256": hashlib.sha256(encoded).hexdigest()}
    return failed


def _judge(projected: dict, *, final: bool) -> dict:
    """공통 판정·값 범위를 표시 예산 안에서 얹는다. 예산 계산에는 미리(final=False) 넣고 마지막에 최종 응답으로 다시 만든다."""
    judged, scope_of_values = outcome.for_call(projected), outcome.value_scope_call(projected)
    summary = projected["summary"]
    if final:
        outcome.attach("call_public_api", projected, judged, value_scope=scope_of_values)
        if scope_of_values is None:
            summary.pop("value_scope", None)
        if len(_serialized(projected)) > _limit():
            summary.pop("value_scope", None)
        if len(_serialized(projected)) > _limit():
            summary["outcome"] = outcome.compact(judged)
    else:
        summary["outcome"] = judged
        if scope_of_values:
            summary["value_scope"] = scope_of_values
    return projected


def _bound_display(projected: dict, source_rows: list[dict], row_offset: int) -> dict:
    _judge(projected, final=False)
    return _judge(_shrink_display(projected, source_rows, row_offset), final=True)


def _shrink_display(projected: dict, source_rows: list[dict], row_offset: int) -> dict:
    if len(_serialized(projected)) <= _limit():
        return projected
    summary, rows = projected["summary"], projected["rows"]
    summary["display_budget_bytes"] = MAX_CALL_BYTES
    summary["display_note"] = "표시 예산으로 창을 줄였습니다. next_row_offset으로 이어 읽거나 fields로 열을 줄이세요. 긴 본문은 text_offset으로 읽으세요."
    projected["truncated"] = True
    if "text" in summary:
        # 한 본문 조각도 실제 반환한 문자 수에 맞춰 이어 읽기 위치를 다시 계산한다.
        text_info = dict(summary["text"])
        summary["text"] = text_info
        name, text = next(iter(rows[0].items()))
        while text and len(_serialized(projected)) > _limit():
            passage_ends = (summary.get("document") or {}).get("passage_ends")
            if passage_ends:
                ends = [end for end in passage_ends if text_info["offset"] < end < text_info["offset"] + len(text)]
                if not ends:
                    return _display_failure(projected)
                text = text[:ends[-1] - text_info["offset"]]
            else:
                text = text[:len(text) // 2]
            rows[0][name] = text
            end = text_info["offset"] + len(text)
            text_info.update(next_offset=end if end < text_info["total_chars"] else None,
                             remaining_chars=max(0, text_info["total_chars"] - end))
            if passage_ends:
                summary["document"] = {**summary["document"], "returned_passages": sum(
                    text_info["offset"] < stop <= end for stop in passage_ends)}
        return projected if text and len(_serialized(projected)) <= _limit() else _display_failure(projected)
    while len(rows) > 1 and len(_serialized(projected)) > _limit():
        rows.pop()
        _row_window(summary, source_rows, row_offset, len(rows))
        cut = [name for row in source_rows[row_offset:row_offset + len(rows)]
               for name, value in _flat_row(row).items() if isinstance(value, str) and len(value) > FILE_CELL_LIMIT]
        summary.pop("cut_cells", None)
        summary.pop("cut_fields", None)
        if cut:
            summary.update(cut_cells=len(cut), cut_fields=list(dict.fromkeys(cut))[:10])
    if len(_serialized(projected)) > _limit():
        _row_window(summary, source_rows, row_offset, 0)
        return _display_failure(projected)
    return projected


def _visible_dates(summary: dict, fields: list[str]) -> dict:
    """검증용으로 남긴 숨은 날짜 열은 공개 요약에서만 뺀다."""
    shown = {_loose(name) for name in fields}
    projected = dict(summary)
    for key in ("date_fields", "date_roles"):
        if key in summary:
            visible = {name: value for name, value in summary[key].items() if _loose(name) in shown}
            if visible:
                projected[key] = visible
            else:
                projected.pop(key, None)
    for key in ("periods", "comparison_groups"):
        if key in summary:
            projected[key] = [_visible_dates(entry, fields) for entry in summary[key]]
    return projected


def _cell_text(value: Any) -> Any:
    return json.dumps(value, ensure_ascii=False, default=str) if isinstance(value, (dict, list)) else value


# 행 안의 중첩 값(선박 입항 details.detail[0].etryptDt)을 열로 펼치는 한도. 넘으면 JSON 글자로 둔다.
NESTED_COLUMNS_LIMIT = 12
NESTED_ITEMS_LIMIT = 3


def _flatten_cell(name: str, value: Any, depth: int = 0) -> dict[str, Any] | None:
    """중첩 값을 「상위.하위」 열로. 한 항목 목록은 풀고 두세 항목은 [i]를 붙인다. 펼칠 수 없으면 None이다.

    JSON 글자로 두면 80자에서 잘려 뒤쪽 값(입항 시각)이 보이지 않았다.
    """
    if isinstance(value, list):
        if not value or len(value) > NESTED_ITEMS_LIMIT or depth > 2:
            return None
        if len(value) == 1:
            return _flatten_cell(name, value[0], depth + 1) if isinstance(value[0], (dict, list)) else {name: value[0]}
        out: dict[str, Any] = {}
        for index, item in enumerate(value):
            part = _flatten_cell(f"{name}[{index}]", item, depth + 1) if isinstance(item, (dict, list)) else {f"{name}[{index}]": item}
            if part is None:
                return None
            out.update(part)
        return out if len(out) <= NESTED_COLUMNS_LIMIT else None
    if isinstance(value, dict):
        if depth > 2:
            return None
        out = {}
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                part = _flatten_cell(f"{name}.{key}", item, depth + 1)
                if part is None:
                    return None
                out.update(part)
            else:
                out[f"{name}.{key}"] = item
        return out if len(out) <= NESTED_COLUMNS_LIMIT else None
    return {name: value}


# '서울 : 좋음,제주 : 보통,…'처럼 이름과 값을 쉼표로 늘어놓은 셀. 80자에서 자르면 뒤쪽 지역이 사라진다.
_PAIR_LIST = re.compile(r"\s*([^,:]{1,20}?)\s*:\s*([^,]{0,30}?)\s*(?:,|$)")
PAIR_LIST_LIMIT = 30


def _pair_list(value: str) -> dict[str, str] | None:
    """「이름 : 값」 목록 셀을 dict로. 셋 이상의 쌍이 셀 전체를 이룰 때만이다."""
    if len(value) <= FILE_CELL_LIMIT or ":" not in value:
        return None
    pairs = _PAIR_LIST.findall(value)
    if not 3 <= len(pairs) <= PAIR_LIST_LIMIT or "".join(f"{k}:{v}" for k, v in pairs).replace(" ", "") != re.sub(r"[\s,]", "", value):
        return None
    return {key.strip(): item.strip() for key, item in pairs}


def _flat_row(row: dict) -> dict:
    flat: dict[str, Any] = {}
    for name, value in row.items():
        part = _flatten_cell(str(name), value) if isinstance(value, (dict, list)) else None
        if part is None and isinstance(value, str) and (pairs := _pair_list(value)) is not None:
            part = {str(name): pairs}
        flat.update(part if part is not None else {str(name): _cell_text(value)})
    return flat


def _content_notes(rows: list[dict]) -> list[dict[str, str]]:
    """붙임 참조뿐인 짧은 안내는 실제 기준을 읽었다고 세지 않게 한다."""
    notes = []
    for row in rows:
        for name, value in row.items():
            if not isinstance(value, str) or not re.search(r"ansCntnCl|answer|content|body", str(name), re.I):
                continue
            text = " ".join(re.sub(r"<[^>]+>", " ", value).split())
            if len(text) <= 200 and re.search(r"(?:붙임|첨부)\s*(?:파일|자료|문서)?.*(?:참고|참조|확인)", text) \
                    and not re.search(r"대상|자격|이하|이상|가구|중복|허용|제한|구비서류|제출\s*서류|신청방법|신청장소|허가증|(?:^|\s)\(?\d+\)", text):
                notes.append({"cause": "attachment_reference_only", "field": str(name),
                              "message": "본문은 붙임·첨부자료를 참고하라는 안내입니다. 첨부의 기준은 아직 확인하지 않았습니다.",
                              "next": "다른 본문·안내를 MCP로 찾고, 첨부 내용을 확보하지 못하면 그 한계를 밝히세요."})
    return notes


def now_kst() -> str:
    """지금 한국 시각. 모델이 「오늘·내일·이번 주말」과 예보 발표 시각(base_time)을 직접 셈하지 않게 한다."""
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M (KST, %a)")


def project_call(result: Any, sent: dict[str, str] | None = None, *, text_offset: int | None = None,
                 row_offset: int = 0, operation: OperationInfo | None = None) -> dict[str, Any]:
    from .publicapi.spec import SUSPENDED_NEXT

    received = bool(getattr(result, "rows", []))
    source_rows = selected_rows(result)
    projection_empty = received and not source_rows
    content_notes = _content_notes(source_rows)
    fields = ((result.summary or {}).get("selection") or {}).get("fields")
    summary = _visible_dates(result.summary, fields) if fields else result.summary
    body_summary = {**summary, **({"content_notes": content_notes} if content_notes else {})}
    passage_ends = (summary.get("document") or {}).get("passage_ends")
    if text_offset is None and passage_ends:
        text_offset = 0
    if text_offset is not None and result.ok and source_rows:
        # 한 행·한 필드만 원문 그대로 이어 읽는다. 여러 행을 임의로 골라 전체인 것처럼 내지 않는다.
        if len(source_rows) != 1 or len(source_rows[0]) != 1:
            message = "긴 글 읽기는 한 행의 한 필드만 가능합니다."
            projected = {"service_id": result.service_id, "operation_id": result.operation_id, "ok": False,
                    "status": result.status, "error": message, "rows": [],
                    "summary": {**body_summary, "returned_rows": 0, "now_kst": now_kst()},
                    "diagnosis": {"cause": "request", "message": message,
                                  "next": "match로 한 행을 고르고 fields에 한 필드만 지정하세요."}}
            return _bound_display(projected, source_rows, row_offset)
        name, value = next(iter(source_rows[0].items()))
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        end = min(text_offset + TEXT_CHARS_LIMIT, len(text))
        if passage_ends:
            ends = [stop for stop in passage_ends if text_offset < stop <= end]
            if ends:
                end = ends[-1]
            body_summary["document"] = {**body_summary["document"], "selected_passages": len(passage_ends),
                                         "returned_passages": len(ends)}
        more = end < len(text)
        info = {"field": name, "offset": text_offset, "total_chars": len(text),
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "next_offset": end if more else None, "remaining_chars": len(text) - end}
        if name in (result.summary.get("markup_fields") or []):
            info["source_format"] = "html"
        # truncated는 이 조각 뒤에 아직 읽지 않은 글이 있다는 뜻이다. 앞 조각을 이미 읽었다고 마지막 조각을 잘림으로 내지 않는다.
        projected = {"service_id": result.service_id, "operation_id": result.operation_id, "ok": True,
                "data_status": "available",
                "status": result.status, "error": result.error, "rows": [{name: text[text_offset:end]}],
                "truncated": more,
                "summary": {**body_summary, "returned_rows": 1, "now_kst": now_kst(), "text": info}}
        if diagnosis := diagnose(result, sent, operation=operation):
            projected["diagnosis"] = {**diagnosis, "page_url": page_url(result.service_id)}
        return _bound_display(projected, source_rows, row_offset)
    # 고른 행 전체에서 row_offset부터 50행을 보인다. 같은 응답이면 고른 순서가 같아 창을 이어 붙여도 겹치거나 빠지지 않는다.
    window = source_rows[row_offset:row_offset + FILE_ROWS_LIMIT]
    shown = [_flat_row(row) for row in window]
    rows = [{name: _cut(value, FILE_CELL_LIMIT) if isinstance(value, str) else value for name, value in row.items()}
            for row in shown]
    # 80자에서 자른 셀(목록·JSON 값은 뒤쪽 항목이 빠진다). 잘린 값을 전부로 읽지 않게 수와 열을 알린다.
    cut = [name for row in shown for name, value in row.items() if isinstance(value, str) and len(value) > FILE_CELL_LIMIT]
    summary = {**body_summary, "provider_requests": result.summary.get("provider_requests", 0),
               "returned_rows": len(rows), "now_kst": now_kst()}
    if projection_empty:
        summary["selection_status"] = "no_display_fields"
    if cut:
        summary["cut_cells"] = len(cut)
        summary["cut_fields"] = [str(name) for name in dict.fromkeys(cut)][:10]
    if len(source_rows) > FILE_ROWS_LIMIT or row_offset:
        _row_window(summary, source_rows, row_offset, len(rows))
        if source_rows and not window:
            # 고른 행은 있는데 창이 끝을 지났다. 자료 없음(no_data)이 아니라 더 볼 행이 없다는 뜻이다.
            summary["window_past_end"] = True
    projected = {
        "service_id": result.service_id,
        "operation_id": result.operation_id,
        "ok": result.ok,
        "data_status": "failed" if not result.ok else "available" if received else "no_data",
        "status": result.status,
        "summary": summary,
        "rows": rows,
        # 보여 주려고 줄인 것(행·셀·미리보기)만 뜻한다. 파일을 앞부분만 받은 것은 summary.partial_file이다.
        # 미리보기를 줄인 것(result.truncated)은 행이 없어 미리보기를 낼 때만 뜻이 있다.
        "truncated": (result.truncated and not received) or len(source_rows) > row_offset + len(rows) or bool(cut),
        "error": result.error,
    }
    if not received:
        projected["preview"] = str(result.preview or "")[:MAX_PREVIEW]
        projected["truncated"] |= len(str(result.preview or "")) > MAX_PREVIEW
    # 문서 설명에 제공 중단 공지가 있으면 실패·0건의 원인으로 먼저 알린다. 활용신청을 권하면 쓸 수 없는 API를
    # 신청하게 된다. 「등록되지 않은 서비스키」는 키가 틀린 것이 아니라 이 API를 아직 활용신청하지 않은 것이다.
    # 모델이 다른 문서로 조용히 넘어가지 않고 사용자에게 할 일을 알리도록 따로 싣는다. 기관 API가 키를 거절한 것은
    # 기관 키 문제라 활용신청이 아니다. sweep은 일부 기간만 실패할 수도 있다.
    suspended = (result.summary.get("document_notes") or {}).get("suspended")
    if suspended and (not result.ok or not rows):
        projected["diagnosis"] = {"cause": "suspended", "message": f"문서 설명에 제공 중단 공지가 있습니다: {suspended}",
                                  "next": SUSPENDED_NEXT, "page_url": page_url(result.service_id)}
    elif (REGISTRATION_ERROR in str(result.error or "") or REGISTRATION_ERROR in str(result.preview or "")) \
            and not result.summary.get("agency_key_refused"):
        projected["registration"] = {
            "needed": True,
            "page_url": page_url(result.service_id),
            "message": "이 서비스키로 이 API를 아직 활용신청하지 않았습니다. 문서 화면에서 활용신청한 뒤 다시 부르세요."
                       " 승인 뒤 호출에 반영되기까지 시간이 걸릴 수 있습니다.",
        }
    else:
        diagnosis = diagnose(result, sent, operation=operation)
        if diagnosis:
            projected["diagnosis"] = {**diagnosis, "page_url": page_url(result.service_id)}
            if not source_rows and (diagnosis.get("cause") == "partial_failure"
                                    or (result.summary.get("scan_diagnosis") or {}).get("cause") == "repeated_page"):
                # 성공한 쪽에서 선택한 행이 없어도 실패한 나머지 범위의 자료 부재를 확정할 수 없다.
                projected["data_status"] = "failed"
            if result.summary.get("provider_result"):
                projected["diagnosis"]["provider_result"] = result.summary["provider_result"]
    # 자료를 더 받은 사실과 모델에 돌려준 행 수를 따로 남긴다.
    return _bound_display(projected, source_rows, row_offset)


def has_values(result: Any) -> bool:
    """값을 받은 조회인가. 실패·0건·자료 없음(NODATA)은 답에 쓴 데이터가 아니므로 장부에 올리지 않는다."""
    if not result.ok:
        return False
    summary = result.summary or {}
    if getattr(result, "rows", None) or any((row or {}).get("rows") for row in summary.get("periods") or []):
        return True
    return summary.get("rows") != 0
