"""Structured logs and dependency-free process metrics."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import UTC, datetime
from threading import Lock

_UUID_PATH = re.compile(
    r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}"
    r"-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}(?=/|$)"
)
_metrics_lock = Lock()
_request_counts: dict[tuple[str, str, int], int] = defaultdict(int)
_request_duration_ms: dict[tuple[str, str], float] = defaultdict(float)


class JsonFormatter(logging.Formatter):
    _standard = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in self._standard and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False, separators=(",", ":"))


def configure_logging(*, debug: bool = False) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.DEBUG if debug else logging.INFO)


def _route_label(path: str) -> str:
    return _UUID_PATH.sub("/{id}", path)


def observe_request(method: str, path: str, status: int, duration_ms: float) -> None:
    route = _route_label(path)
    with _metrics_lock:
        _request_counts[(method, route, status)] += 1
        _request_duration_ms[(method, route)] += duration_ms


def render_metrics() -> str:
    lines = [
        "# HELP ecom_http_requests_total HTTP requests handled by this process.",
        "# TYPE ecom_http_requests_total counter",
    ]
    with _metrics_lock:
        for (method, route, status), count in sorted(_request_counts.items()):
            lines.append(
                f'ecom_http_requests_total{{method="{method}",route="{route}",'
                f'status="{status}"}} {count}'
            )
        lines.extend(
            [
                "# HELP ecom_http_request_duration_ms_sum Cumulative request time.",
                "# TYPE ecom_http_request_duration_ms_sum counter",
            ]
        )
        for (method, route), duration in sorted(_request_duration_ms.items()):
            lines.append(
                f'ecom_http_request_duration_ms_sum{{method="{method}",route="{route}"}} '
                f"{duration:.3f}"
            )
    return "\n".join(lines) + "\n"
