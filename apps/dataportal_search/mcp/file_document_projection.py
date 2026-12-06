"""기존 호출 투영에 PDF 본문 조각의 쪽 범위만 붙인다."""
from .call_projection import project_call as _project_call


def project_call(result, sent=None, *, text_offset=None, row_offset=0, operation=None):
    projected = _project_call(result, sent, text_offset=text_offset, row_offset=row_offset, operation=operation)
    spans = getattr(result, "document_spans", ())
    if spans and projected.get("ok") and projected.get("rows"):
        text = projected["summary"].get("text")
        offset = text["offset"] if text else 0
        field = text["field"] if text else next(iter(projected["rows"][0]), "content")
        length = len(str(projected["rows"][0].get(field, "")))
        pages = [page for start, end, page in spans if start < offset + length and end > offset]
        if pages:
            projected["summary"]["document"] = {**projected["summary"]["document"],
                                                   "page_range": [min(pages), max(pages)]}
    return projected
