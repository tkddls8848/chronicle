"""질문 세대 선택에 필요한 상태만 읽는다. 작업 본문·이력은 보관하지 않는다."""
import json


class StateReader:
    def __init__(self, stream):
        self.stream, self.buffer, self.position, self.eof = stream, "", 0, False
        self.decoder = json.JSONDecoder()

    def more(self):
        block = self.stream.read(65536)
        self.buffer = self.buffer[self.position:] + block
        self.position = 0
        self.eof = not block

    def character(self):
        while True:
            while self.position < len(self.buffer) and self.buffer[self.position].isspace():
                self.position += 1
            if self.position < len(self.buffer):
                return self.buffer[self.position]
            if self.eof:
                return ""
            self.more()

    def take(self, expected):
        if self.character() != expected:
            raise ValueError("invalid_generation_state")
        self.position += 1

    def value(self):
        self.character()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer, self.position)
                # 숫자가 블록 경계에서 잘렸을 수도 있다.
                if end < len(self.buffer) or self.eof:
                    self.position = end
                    return value
            except ValueError:
                if self.eof:
                    raise
            self.more()

    def members(self):
        self.take("{")
        if self.character() != "}":
            while True:
                key = self.value()
                if not isinstance(key, str):
                    raise ValueError("invalid_generation_state")
                self.take(":")
                yield key
                if self.character() == "}":
                    break
                self.take(",")
        self.take("}")

    def elements(self):
        self.take("[")
        if self.character() != "]":
            while True:
                yield
                if self.character() == "]":
                    break
                self.take(",")
        self.take("]")

    def skip(self):
        first = self.character()
        if first == "{":
            for _ in self.members():
                self.skip()
        elif first == "[":
            for _ in self.elements():
                self.skip()
        else:
            self.value()

    def status(self):
        status = None
        for key in self.members():
            if key == "status":
                status = self.value()
            else:
                self.skip()
        if status is None:
            raise ValueError("invalid_generation_state")
        return status


def read_state(stream, *, require_complete):
    reader = StateReader(stream)
    state = dict(has_requests=False, requests_complete=True, batches_complete=True)
    for key in reader.members():
        if key in ("identity", "selection"):
            state[key] = reader.value()
        elif key == "requests" and require_complete:
            for _ in reader.members():
                state["has_requests"] = True
                state["requests_complete"] &= reader.status() in ("done", "superseded")
        elif key == "batches" and require_complete:
            for _ in reader.elements():
                state["batches_complete"] &= reader.status() in ("collected", "rejected")
        else:
            reader.skip()
    if reader.character():
        raise ValueError("invalid_generation_state")
    return state
