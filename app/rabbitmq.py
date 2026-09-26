"""Async RabbitMQ connection/channel, lazily created and shared."""

import aio_pika

from .config import settings

_connection: aio_pika.abc.AbstractRobustConnection | None = None
_channel: aio_pika.abc.AbstractRobustChannel | None = None


async def get_rabbitmq_channel() -> aio_pika.abc.AbstractRobustChannel:
    global _connection, _channel
    if _connection is None or _connection.is_closed:
        _connection = await aio_pika.connect_robust(settings.rabbitmq_url)
        _channel = await _connection.channel()
    return _channel


async def close_rabbitmq() -> None:
    global _connection, _channel
    if _connection is not None and not _connection.is_closed:
        await _connection.close()
    _connection = None
    _channel = None
