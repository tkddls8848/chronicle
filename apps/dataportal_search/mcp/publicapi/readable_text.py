"""기관 본문의 HTML·표를 읽을 글로 바꾼다."""

from __future__ import annotations

import html.parser
import re
from copy import copy
from typing import Any
from xml.etree import ElementTree


# 기관이 JSON 값에 남긴 HTML 엔티티(&lt;1, &apos;). 그대로 두면 수 비교·통계에서 빠진다.
_HTML_ENTITY = re.compile(r"&(?:[a-zA-Z]{2,8}|#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6});")


class _ReadableText(html.parser.HTMLParser):
    """편집기 HTML을 읽을 글로 옮긴다. 주석(한글 편집기의 data-hwpjson)·script·style·속성은 버리고
    문단·줄바꿈과 링크 주소는 남긴다. 표는 행을 줄로, 칸을 ' | '로 잇고 병합 칸(rowspan·colspan)을 격자대로
    채워 행·칸의 값 관계를 보존한다. 칸 안의 문단·줄바꿈은 칸 안 공백이다."""

    _BLOCKS = frozenset({"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
                         "blockquote", "pre", "hr", "dt", "dd", "br"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.links: list[tuple[str, list[str], int]] = []
        # 열린 표마다 {"items": [행(칸 목록) 또는 칸 밖 글], "row": 현재 행|None, "cell": 현재 칸|None,
        # "loose": 아직 자리를 정하지 않은 칸 밖 글(caption·행 사이 설명)}. 칸 밖 글은 원문 순서대로 행 사이에 둔다.
        self.tables: list[dict[str, Any]] = []
        # 깊이 제한을 넘은 안쪽 표의 깊이. 그 표는 칸 구조 없이 글로만 낸다.
        self.flat = 0
        self.notes: set[str] = set()

    def _sink(self) -> list[str] | None:
        """지금 글을 쌓을 곳. 표 안이지만 칸 밖인 글(칸 사이 공백)은 버린다."""
        if not self.tables:
            return self.parts
        table = self.tables[-1]
        # caption·칸 밖 글은 버리지 않고 원문 순서대로 행 사이에 둔다.
        return table["cell"]["text"] if table["cell"] is not None else table["loose"]

    @staticmethod
    def _flush_loose(table: dict[str, Any]) -> None:
        text = " ".join("".join(table["loose"]).split())
        if text:
            table["items"].append(text)
        table["loose"] = []

    def _close_cell(self, table: dict[str, Any]) -> None:
        if table["cell"] is not None:
            if table["row"] is None:
                table["row"] = []
            table["row"].append(table["cell"])
            table["cell"] = None

    def _close_row(self, table: dict[str, Any]) -> None:
        self._close_cell(table)
        if table["row"] is not None:
            table["items"].append(table["row"])
            table["row"] = None

    def _span(self, attrs: list[tuple[str, str | None]], name: str) -> int:
        """적힌 병합 칸 수. 한도를 넘는지는 렌더 전에 본다(조용히 줄이지 않는다). ASCII 숫자만 인정하고,
        자릿수가 너무 많으면 수로 바꾸지 않고 한도 초과로 본다. 숫자가 아닌 값(²·전각 숫자)은 1칸이다."""
        value = next((value or "" for key, value in attrs if key == name), "").strip()
        if not value:
            return 1
        if not (value.isascii() and value.isdigit()):
            self.notes.add("표의 병합 칸 값이 숫자가 아니어서 1칸으로 읽었습니다.")
            return 1
        if len(value) > 4:
            return 10 ** 4
        return max(1, int(value))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "table" and (self.flat or len(self.tables) >= TABLE_MAX_DEPTH):
            self.flat += 1
            self.notes.add("깊게 중첩된 표는 칸 구조 없이 글로 냈습니다.")
        elif tag in ("tr", "td", "th") and self.flat:
            sink = self._sink()
            if sink is not None:
                sink.append(" | " if tag != "tr" else " / ")
        elif tag == "table":
            self.tables.append({"items": [], "row": None, "cell": None, "loose": []})
        elif tag == "tr" and self.tables:
            self._close_row(self.tables[-1])
            self._flush_loose(self.tables[-1])
            self.tables[-1]["row"] = []
        elif tag in ("td", "th") and self.tables:
            table = self.tables[-1]
            self._close_cell(table)
            if table["row"] is None:
                self._flush_loose(table)
            table["cell"] = {"text": [], "rowspan": self._span(attrs, "rowspan"), "colspan": self._span(attrs, "colspan")}
        elif tag in self._BLOCKS:
            sink = self._sink()
            if sink is not None:
                sink.append(" " if self.tables else "\n")
        elif tag == "a":
            sink = self._sink()
            if sink is not None:
                href = next((value or "" for name, value in attrs if name == "href"), "")
                self.links.append((href, sink, len(sink)))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self.skip = max(self.skip - 1, 0)
        elif tag == "table" and self.flat:
            self.flat -= 1
        elif tag in ("td", "th", "tr") and self.flat:
            pass
        elif tag in ("td", "th") and self.tables:
            self._close_cell(self.tables[-1])
        elif tag == "tr" and self.tables:
            self._close_row(self.tables[-1])
            self._flush_loose(self.tables[-1])
        elif tag == "table" and self.tables:
            table = self.tables.pop()
            self._close_row(table)
            rendered = self._table_text(table)
            sink = self._sink()
            if sink is not None and rendered:
                # 표 안의 표는 바깥 칸 안 글로 평탄화한다.
                sink.append(" " + rendered.replace("\n", " / ") + " " if self.tables else "\n" + rendered + "\n")
        elif tag in self._BLOCKS:
            sink = self._sink()
            if sink is not None:
                sink.append(" " if self.tables else "\n")
        elif tag == "a" and self.links:
            href, sink, start = self.links.pop()
            if (href.startswith(("http://", "https://", "/", "./", "../"))
                    or ("?" in href and not re.match(r"[\w+.-]+:", href))) and "".join(sink[start:]).strip() != href:
                sink.append(f"({href})")

    def handle_data(self, data: str) -> None:
        sink = self._sink()
        if not self.skip and sink is not None:
            sink.append(data)

    def unknown_decl(self, data: str) -> None:
        # 마크업 안의 CDATA 구역은 HTMLParser가 글로 넘기지 않는다. 버리면 본문이 사라지고 번호만 남는다.
        if data.startswith("CDATA["):
            inner = data[len("CDATA["):]
            if _MARKUP.search(inner):
                nested = _ReadableText()
                nested.feed(inner)
                nested.close()
                self.notes.update(nested.notes)
                inner = nested.text()
            self.handle_data(inner)

    def _table_text(self, table: dict[str, Any]) -> str:
        self._close_row(table)
        self._flush_loose(table)
        return self._render(table["items"])

    @staticmethod
    def _cell_text(cell: dict[str, Any]) -> str:
        return " ".join("".join(cell["text"]).split())

    @staticmethod
    def _grid_width(rows: list[list[dict[str, Any]]]) -> int:
        """rowspan이 아래 행으로 이어 차지하는 칸까지 센 실제 격자 너비."""
        carried: dict[int, int] = {}
        width = 0
        for row in rows:
            column, cells = 0, list(row)
            taken = {spot for spot, left in carried.items() if left > 0}
            while cells:
                while column in taken:
                    column += 1
                cell = cells.pop(0)
                for offset in range(cell["colspan"]):
                    if cell["rowspan"] > 1:
                        carried[column + offset] = max(carried.get(column + offset, 0), cell["rowspan"])
                column += cell["colspan"]
            width = max(width, column, max(taken, default=-1) + 1)
            carried = {spot: left - 1 for spot, left in carried.items() if left - 1 > 0}
        return width

    def _render(self, items: list[Any]) -> str:
        """칸 격자. rowspan 칸은 아래 행에 같은 값을 다시 적고, colspan 칸은 첫 칸에 값·나머지는 빈 칸이다.
        행 끝 빈 칸도 자리를 지키고 칸 밖 글은 원문 자리에 둔다. 칸이 모두 빈 행은 빈 줄로 경계를 남긴다.
        큰 표(행·실제 격자 너비·병합 칸 수가 한도를 넘음)는 병합을 풀지 않고 행마다 칸 글만 잇는다(값은 버리지 않는다)."""
        rows = [item for item in items if isinstance(item, list)]
        huge_span = any(cell["colspan"] > TABLE_MAX_COLUMNS or cell["rowspan"] > TABLE_MAX_ROWS
                        for row in rows for cell in row)
        if len(rows) > TABLE_MAX_ROWS or huge_span or self._grid_width(rows) > TABLE_MAX_COLUMNS:
            self.notes.add("표가 커서 병합 칸 관계를 재구성하지 않았습니다.")
            lines = ["(표가 커서 병합 칸 관계를 재구성하지 않았습니다)"]
            for item in items:
                lines.append(item if isinstance(item, str) else " | ".join(self._cell_text(cell) for cell in item))
            return "\n".join(lines)
        width = self._grid_width(rows)
        pending: dict[int, tuple[str, int]] = {}
        lines = []
        for row in items:
            if isinstance(row, str):
                lines.append(row)
                continue
            cells, out, column = list(row), [], 0
            while cells or any(spot >= column for spot in pending):
                if column in pending:
                    text, left = pending.pop(column)
                    out.append(text)
                    if left > 1:
                        pending[column] = (text, left - 1)
                    column += 1
                    continue
                if not cells:
                    out.append("")
                    column += 1
                    continue
                cell = cells.pop(0)
                text = " ".join("".join(cell["text"]).split())
                for offset in range(cell["colspan"]):
                    value = text if offset == 0 else ""
                    out.append(value)
                    if cell["rowspan"] > 1:
                        pending[column + offset] = (value, cell["rowspan"] - 1)
                column += cell["colspan"]
            out += [""] * (width - len(out))
            # 칸이 모두 빈 행도 원문의 행 경계다. 빈 줄 하나로 남긴다.
            lines.append(" | ".join(out) if any(out) else "")
        return "\n".join(lines)

    def close(self) -> None:
        super().close()
        while self.tables:
            table = self.tables.pop()
            self._close_row(table)
            rendered = self._table_text(table)
            sink = self._sink()
            if sink is not None and rendered:
                sink.append("\n" + rendered + "\n")

    def text(self) -> str:
        lines = (re.sub(r"[ \t\u00a0\u3000]+", " ", line).strip() for line in "".join(self.parts).split("\n"))
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# 태그 문법일 때만 마크업으로 본다. 평문의 부등호('소득 <1억', 'a<b')는 그대로 둔다.
_MARKUP = re.compile(
    r"<!--|</?(?:p|br|span|div|font|table|tbody|thead|tr|td|th|a|b|strong|i|em|u|ul|ol|li|img|hr|sup|sub|"
    r"h[1-6]|col|colgroup|caption|pre|blockquote|center|script|style|o:p)"
    r"(?:\s+[\w:-]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+))?)*\s*/?>",
    re.IGNORECASE,
)
# 표 렌더링 한도. 넘으면 조용히 버리지 않고 단순 모드로 낸다.
TABLE_MAX_ROWS = 200
TABLE_MAX_COLUMNS = 50
TABLE_MAX_DEPTH = 3
_CDATA_VALUE = re.compile(r"\s*<!\[CDATA\[(.*?)\]\]>\s*", re.DOTALL)


def _html_element(node: ElementTree.Element) -> bool:
    name = str(node.tag).rsplit("}", 1)[-1].lower()
    return name in {"html", "head", "body"} or bool(_MARKUP.fullmatch(f"<{name}>"))


def _nested_xml_text(value: str, markup: set[str], key: str, notes: set[str] | None) -> str | None:
    """XML 값의 같은 부모에 있는 잎 표현만 겹침을 뺀다. 다른 부모와 HTML 문단·표는 그대로 둔다."""
    if not value.lstrip().startswith("<") or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", value, re.I):
        return None
    try:
        root = ElementTree.fromstring(value)
    except (ElementTree.ParseError, ValueError):
        return None
    if not len(root) or _html_element(root):
        return None
    stack = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        if depth >= 64:
            return None  # 깊은 구조는 기존 마크업 읽기로 남긴다.
        stack.extend((child, depth + 1) for child in node)

    def readable(text: str) -> str:
        return _readable_string(text.strip(), markup, key, notes, nested=False)

    def walk(node: ElementTree.Element) -> list[str]:
        parts, seen = [], set()
        if own := readable(node.text or ""):
            parts.append(own)
        for child in node:
            if _html_element(child):
                visible = copy(child)
                visible.tail = None
                text = readable(ElementTree.tostring(visible, encoding="unicode"))
                if text:
                    parts.append(text)
            elif len(child):
                parts.extend(walk(child))
            elif (text := readable(child.text or "")) and text not in seen:
                parts.append(text)
                seen.add(text)
            if tail := readable(child.tail or ""):
                parts.append(tail)
        return parts

    markup.add(key)
    return "\n".join(walk(root))


def _readable_values(value: Any, markup: set[str], key: str = "", notes: set[str] | None = None) -> Any:
    """값 안의 HTML 엔티티(&lt;1 → <1)를 풀고, 편집기 HTML 본문은 읽을 글로 바꾼다. 바꾼 필드 이름을 ``markup``에 모은다."""
    if isinstance(value, dict):
        return {name: _readable_values(item, markup, str(name), notes) for name, item in value.items()}
    if isinstance(value, list):
        return [_readable_values(item, markup, key, notes) for item in value]
    if not isinstance(value, str):
        return value
    return _readable_string(value, markup, key, notes)


def _readable_string(value: str, markup: set[str], key: str, notes: set[str] | None, *, nested: bool = True) -> str:
    # JSON 값 전체를 XML CDATA 포장째 주는 기관이 있다('<![CDATA[강원특별자치도]]>'). 값 전체가 포장일 때만 벗긴다.
    wrapped = _CDATA_VALUE.fullmatch(value)
    value = wrapped.group(1) if wrapped else value
    # XML 안의 HTML은 엔티티로 한 번 더 감싸 오기도 한다(&lt;span&gt;). 엔티티를 먼저 풀고 태그 문법을 본다.
    text = html.unescape(value) if _HTML_ENTITY.search(value) else value
    if nested and (structured := _nested_xml_text(text, markup, key, notes)) is not None:
        return structured
    if _MARKUP.search(text):
        parser = _ReadableText()
        parser.feed(text)
        parser.close()
        markup.add(key)
        if notes is not None:
            notes.update(parser.notes)
        return parser.text()
    return text
