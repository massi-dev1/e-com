"""Test/manual email, SMS, and voice adapter; live providers remain disabled."""

from dataclasses import dataclass
from uuid import UUID

from app.config import settings
from app.errors import AppError, ErrorCode


@dataclass(frozen=True)
class DeliveredMessage:
    destination: str
    template: str
    secret: str
    challenge_id: UUID


class TestMessageSender:
    def __init__(self) -> None:
        self.messages: list[DeliveredMessage] = []

    async def send(
        self,
        *,
        destination: str,
        template: str,
        secret: str,
        challenge_id: UUID,
    ) -> None:
        if settings.messaging_mode not in {"test", "manual"}:
            raise AppError(
                ErrorCode.DEPENDENCY_UNAVAILABLE,
                "Messaging is not configured.",
                503,
                retryable=True,
            )

        self.messages.append(
            DeliveredMessage(
                destination=destination,
                template=template,
                secret=secret,
                challenge_id=challenge_id,
            )
        )

    def clear(self) -> None:
        self.messages.clear()


message_sender = TestMessageSender()
