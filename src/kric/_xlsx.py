"""공개 XLSX 파일을 읽는 공통 규칙."""

from __future__ import annotations

import re
from typing import Any
from zipfile import BadZipFile
import zlib

from openpyxl.utils.exceptions import InvalidFileException

#: 깨지거나 암호가 걸린 통합 문서를 열거나 행을 읽을 때 openpyxl·zipfile이 내는 예외. XML 오류(ParseError)는 SyntaxError의 하위다.
WORKBOOK_ERRORS = (
    BadZipFile, InvalidFileException, SyntaxError, ValueError, KeyError, IndexError, TypeError, OverflowError, OSError, EOFError,
    RuntimeError, zlib.error,
)

_ZERO_PADDED_NUMBER_FORMAT = re.compile(r"(?P<prefix>(?:\\.)*)(?P<zeros>0+)$")


def cell_value(cell: Any) -> object:
    """0 패딩과 이스케이프된 접두사가 있는 수치 서식을 표시 문자열로 보존한다."""
    value = cell.value
    number_format = cell.number_format
    zero_padded = (
        _ZERO_PADDED_NUMBER_FORMAT.fullmatch(number_format)
        if isinstance(number_format, str)
        else None
    )
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and float(value).is_integer()
        and zero_padded is not None
    ):
        prefix = re.sub(r"\\(.)", r"\1", zero_padded.group("prefix"))
        return f"{prefix}{int(value):0{len(zero_padded.group('zeros'))}d}"
    return value
