"""Private object-storage contract and deterministic test adapter.

The test adapter is an in-memory stand-in only; live S3-compatible clients are
not configured here and private objects are never exposed through public URLs.
"""

from dataclasses import dataclass
from typing import Protocol

from app.config import settings
from app.errors import AppError, ErrorCode


class PrivateObjectStorage(Protocol):
    """Operations required by callers of private object storage."""

    async def put(self, object_key: str, content: bytes, *, content_type: str) -> None: ...

    async def get(self, object_key: str) -> bytes: ...

    async def delete(self, object_key: str) -> None: ...


@dataclass(frozen=True)
class StoredObject:
    content: bytes
    content_type: str


class TestPrivateObjectStorage:
    """Mode-gated in-memory storage for tests; it has no public-access path."""

    def __init__(self) -> None:
        self.objects: dict[str, StoredObject] = {}

    async def put(self, object_key: str, content: bytes, *, content_type: str) -> None:
        self._require_test_mode()
        self.objects[object_key] = StoredObject(content=content, content_type=content_type)

    async def get(self, object_key: str) -> bytes:
        self._require_test_mode()
        try:
            return self.objects[object_key].content
        except KeyError as exc:
            raise AppError(
                ErrorCode.RESOURCE_NOT_FOUND,
                "The private object was not found.",
                404,
            ) from exc

    async def delete(self, object_key: str) -> None:
        self._require_test_mode()
        self.objects.pop(object_key, None)

    def clear(self) -> None:
        self.objects.clear()

    @staticmethod
    def _require_test_mode() -> None:
        if settings.storage_mode not in {"test", "manual"}:
            raise AppError(
                ErrorCode.DEPENDENCY_UNAVAILABLE,
                "Private object storage is not configured.",
                503,
                retryable=True,
            )


_test_storage = TestPrivateObjectStorage()


def private_object_storage() -> PrivateObjectStorage:
    """Return the configured private adapter; production stays gated."""
    if settings.storage_mode in {"test", "manual"}:
        return _test_storage
    raise AppError(
        ErrorCode.DEPENDENCY_UNAVAILABLE,
        "Private object storage is not configured.",
        503,
        retryable=True,
    )
