"""Celery application and RabbitMQ configuration."""

from celery import Celery

from .config import settings

celery_app = Celery("commerce", broker=settings.rabbitmq_url)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
)
celery_app.autodiscover_tasks(["app"])
