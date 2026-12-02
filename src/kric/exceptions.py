"""KRIC 요청·응답 오류를 호출자가 구분할 수 있게 한다."""


class KricError(Exception):
    """KRIC provider의 모든 예외 기반 클래스."""


class KricAuthError(KricError):
    """서비스키가 없거나 유효하지 않거나 접근이 거부된 경우."""


class KricRateLimitError(KricError):
    """호출량 또는 할당량 제한을 받은 경우."""


class KricInvalidParameterError(KricError):
    """요청 전에 발견한 잘못된 인자."""


class KricNetworkError(KricError):
    """KRIC 서버까지 연결하거나 응답을 읽지 못한 경우."""


class KricServerError(KricError):
    """KRIC 오류 응답 또는 문서화되지 않은 응답 구조."""


class KricNoDataError(KricServerError):
    """KRIC가 resultCode 03으로 해당 조회의 데이터 부재를 명시한 경우."""


class KricSchemaDriftError(KricServerError):
    """원천 형식이 바뀌어 모델 필드가 읽는 키(XLSX·CSV는 헤더)가 응답 전체에서 사라진 경우.

    `endpoint`는 원천 operation·파일, `missing_fields`는 사라진 모델 필드 → 원천 키 목록,
    `unexpected_keys`는 응답에서 처음 보는 키 일부, `unverified_fields`는 실응답으로 확인하지 못한
    필드(표가 틀렸을 수 있음)다. 값은 담지 않는다.
    """

    def __init__(
        self,
        endpoint: str,
        missing_fields: dict[str, tuple[str, ...]],
        unexpected_keys: tuple[str, ...] = (),
        *,
        unverified_fields: tuple[str, ...] = (),
    ) -> None:
        missing = "; ".join(
            f"{name}({'|'.join(keys)})" + ("[미검증]" if name in unverified_fields else "")
            for name, keys in missing_fields.items()
        )
        message = f"{endpoint}: source fields disappeared — {missing}"
        if unexpected_keys:
            message += f" / unexpected keys: {', '.join(unexpected_keys)}"
        super().__init__(message)
        self.endpoint = endpoint
        self.missing_fields = missing_fields
        self.unexpected_keys = unexpected_keys
        self.unverified_fields = unverified_fields


class KricSchemaDriftWarning(UserWarning):
    """`schema_drift="warn"`이거나 미검증 필드만 사라졌을 때 형식 변경을 알리는 경고."""


class KricStorageConfigurationError(KricError):
    """RustFS/S3 endpoint, bucket 또는 저장소 수명주기 설정이 올바르지 않은 경우."""
