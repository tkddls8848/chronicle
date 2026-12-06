"""도구 응답이 낸 판정을 호출 하나의 관측으로 흘려 보내는 인터페이스.

질문 단위 진행 장부(C 묶음)가 나중에 이 sink를 열어 받는다. 여기서는 정의와 호출 지점뿐이다.
sink가 열려 있지 않으면 아무 일도 하지 않고, 어떤 값도 저장·전송·기록하지 않는다. 호출별 ContextVar라
병렬 호출이 서로의 관측을 섞지 않으며 전역 「마지막 결과」 슬롯도 없다.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator


@dataclass(frozen=True)
class Observation:
    """한 번의 도구 응답에서 가림 후·축약 전에 관측한 사실. 원 행·본문·조건 값은 담지 않는다."""

    tool: str
    verdict: str
    terminal: bool | None
    scope_kind: str | None
    target: dict[str, Any] = field(default_factory=dict)
    units: dict[str, Any] = field(default_factory=dict)
    reason_code: str | None = None


_sink: ContextVar[list[Observation] | None] = ContextVar("evidence_observation_sink", default=None)


@contextmanager
def capture() -> Iterator[list[Observation]]:
    """이 블록 안에서 일어난 도구 관측을 모은다(호출별 sink). 블록 밖으로 나가면 닫힌다.

    바깥에 열린 sink가 있으면(등록 경계의 호출별 sink 안에서 다시 여는 경우) 블록을 마칠 때 모은 관측을 바깥에도 전한다.
    """
    seen: list[Observation] = []
    outer = _sink.get()
    token = _sink.set(seen)
    try:
        yield seen
    finally:
        _sink.reset(token)
        if outer is not None:
            outer.extend(seen)


def emit(tool: str, outcome: dict[str, Any]) -> None:
    """공통 판정에서 관측 하나를 만들어 열린 sink에만 보낸다. 닫혀 있으면 곧바로 돌아온다."""
    sink = _sink.get()
    if sink is None:
        return
    scope = outcome.get("scope_checked") or {}
    reason = outcome.get("reason") or {}
    sink.append(Observation(
        tool=tool, verdict=str(outcome.get("verdict")), terminal=outcome.get("terminal"),
        scope_kind=scope.get("kind"), target=dict(scope.get("target") or {}), units=dict(scope.get("units") or {}),
        reason_code=reason.get("code") if isinstance(reason, dict) else None,
    ))
