"""원천 응답 형식 변경(schema drift) 감지.

식별 필드는 `require_fields`가 행마다 검사하지만 선택 필드는 `raw.get()`으로 읽어 키가 사라져도
None이 된다. 그래서 응답(파일) 단위로 "모델 필드가 읽는 원천 키(XLSX·CSV는 헤더)가 모든 행에서
하나도 없는지"를 본다. 값이 빈 것(`""`, null), 일부 행에만 없는 것은 정상이다. 알려진 키 밖의 새 키는
실패 사유가 아니고, 실패할 때 메시지에만 싣는다(최대 10개).

## 검증된 필드와 미검증 필드

- 검증(`SourceFields(verified=True)`): 실제 응답·파일로 키가 온다는 것을 확인한 필드. 사라지면
  클라이언트 모드(기본 `schema_drift="raise"`)를 따라 `KricSchemaDriftError`를 낸다.
- 미검증(`verified=False` 또는 `unverified`에 든 필드): 표본이 한두 행뿐이거나 시험 fixture로만 아는
  필드. 표가 틀렸을 수 있으므로 사라져도 모드와 무관하게 `KricSchemaDriftWarning` 경고만 낸다.
  검증된 필드와 함께 사라지면 예외 메시지에 `[미검증]`으로 실린다.

어떤 경우든 형식 변경을 찾으면 `kric` logger에 WARNING을 남긴다(키 이름만, 값 없음).

미검증 필드를 검증으로 올리는 법:

1. 여러 역·노선·날짜로 읽기 전용 GET을 해 실제 응답을 뜬다(서비스키는 출력하지 않는다).
2. 행 몇 개를 `tests/data/live_<YYYYMMDD>/`에 남기고 출처를 그 폴더 README에 적는다.
3. 그 표의 `verified=False`(또는 `unverified`의 필드)를 지운다. 실측과 다른 키는 파서와 표를 함께
   실측에 맞추고, 원천이 통째로 안 보내는 필드는 표에서 빼 `known_keys`로 옮긴다.
4. `tests/test_schema_drift.py`에 새 표본이 현재 표와 맞는다는 시험을 더한다.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .exceptions import KricInvalidParameterError, KricSchemaDriftError, KricSchemaDriftWarning

SchemaDriftMode = Literal["raise", "warn"]
SCHEMA_DRIFT_MODES: tuple[SchemaDriftMode, ...] = ("raise", "warn")

_MAX_UNEXPECTED_KEYS = 10
logger = logging.getLogger("kric")


@dataclass(frozen=True)
class SourceFields:
    """원천 하나의 모델 필드 → 원천 키 표. `known_keys`는 파서가 읽는 나머지 키다."""

    fields: Mapping[str, tuple[str, ...]]
    verified: bool = True
    unverified: frozenset[str] = field(default_factory=frozenset)
    known_keys: frozenset[str] = field(default_factory=frozenset)

    def is_verified(self, name: str) -> bool:
        return self.verified and name not in self.unverified


def validate_schema_drift_mode(mode: str) -> SchemaDriftMode:
    if mode == "raise":
        return "raise"
    if mode == "warn":
        return "warn"
    raise KricInvalidParameterError(f"schema_drift must be one of {SCHEMA_DRIFT_MODES}, got {mode!r}")


def check_schema_drift(
    rows: Iterable[Mapping[str, Any]] | Iterable[str],
    spec: SourceFields,
    *,
    endpoint: str,
    mode: SchemaDriftMode = "raise",
) -> None:
    """`rows`는 응답 행(객체) 목록 또는 XLSX·CSV 헤더 목록이다. 빈 헤더 셀은 무시한다."""
    present: set[str] = set()
    count = 0
    for row in rows:
        if isinstance(row, Mapping):
            count += 1
            present.update(str(key) for key in row)
        elif isinstance(row, str) and row.strip():
            count += 1
            present.add(row.strip())
    if not count:
        return
    missing = {
        name: keys for name, keys in spec.fields.items() if not any(key in present for key in keys)
    }
    if not missing:
        return
    known = set(spec.known_keys).union(*spec.fields.values())
    unexpected = tuple(sorted(present - known))[:_MAX_UNEXPECTED_KEYS]
    unverified = tuple(name for name in missing if not spec.is_verified(name))
    error = KricSchemaDriftError(endpoint, missing, unexpected, unverified_fields=unverified)
    logger.warning("%s", error)
    # 미검증 필드만 사라졌으면 표가 틀렸을 수 있으므로 모드와 무관하게 경고만 낸다.
    if mode == "warn" or len(unverified) == len(missing):
        warnings.warn(str(error), KricSchemaDriftWarning, stacklevel=3)
        return
    raise error
