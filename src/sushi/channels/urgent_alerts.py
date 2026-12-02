"""Forever-free ntfy Priority 5 urgent alert delivery."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from sushi.core.config import SushiConfig
from sushi.core.redaction import redact_secrets

logger = logging.getLogger(__name__)


class AlertDeliveryError(RuntimeError):
    """Raised when an urgent alert fails to deliver to a configured ntfy server."""

    def __init__(self, *, status_code: int | None, reason: str) -> None:
        self.status_code = status_code
        self.reason = reason
        super().__init__(f"ntfy delivery failed (status={status_code}): {reason}")


@dataclass(frozen=True, slots=True)
class AlertSent:
    """Returned when an urgent ntfy alert is accepted by the server."""

    topic: str
    status_code: int


@dataclass(frozen=True, slots=True)
class AlertSkipped:
    """Returned when urgent alerts are unconfigured (e.g., NTFY_TOPIC unset)."""

    reason: str


AlertResult = AlertSent | AlertSkipped


async def send_urgent_alert(
    config: SushiConfig,
    *,
    title: str,
    message: str,
    click_url: str | None = None,
    tags: str = "rotating_light,sushi",
    client: httpx.AsyncClient | None = None,
    timeout: float = 10.0,
) -> AlertResult:
    """Send a Priority 5 (DND-override) push notification via ntfy.

    When `NTFY_TOPIC` is unset, logs a structured WARNING and returns `AlertSkipped`.
    When configured, HTTP or transport errors raise `AlertDeliveryError`.
    """
    topic = config.ntfy_topic.strip()
    if not topic:
        logger.warning(
            "urgent_alert.skipped reason=NTFY_TOPIC_unset title=%s", title
        )
        return AlertSkipped(reason="NTFY_TOPIC unset")

    server = config.ntfy_server.rstrip("/") or "https://ntfy.sh"
    url = f"{server}/{topic}"
    headers: dict[str, str] = {
        "Priority": "5",
        "Title": title,
        "Tags": tags,
    }
    if click_url:
        headers["Click"] = click_url

    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout)
    try:
        try:
            response = await http.post(
                url,
                content=message.encode("utf-8"),
                headers=headers,
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            reason = redact_secrets(f"{type(exc).__name__}: {exc}", config=config)
            safe_url = redact_secrets(url, config=config)
            logger.error("urgent_alert.transport_failed url=%s err=%s", safe_url, reason)
            raise AlertDeliveryError(status_code=None, reason=reason) from exc

        if response.status_code >= 400:
            raw_reason = response.text[:200].strip() or f"HTTP {response.status_code}"
            reason = redact_secrets(raw_reason, config=config)
            safe_url = redact_secrets(url, config=config)
            logger.error(
                "urgent_alert.http_failed url=%s status=%s reason=%s",
                safe_url,
                response.status_code,
                reason,
            )
            raise AlertDeliveryError(status_code=response.status_code, reason=reason)

        return AlertSent(topic=topic, status_code=response.status_code)
    finally:
        if owns_client:
            await http.aclose()
