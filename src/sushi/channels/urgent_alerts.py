"""Forever-free ntfy Priority 5, CallMeBot Telegram Voice, and opt-in Twilio Voice cascade."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import inspect
import logging
import re
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import quoteattr as xml_quoteattr

import httpx

from sushi.core.config import SushiConfig, is_indian_sender_number
from sushi.core.privacy_guard import PrivacyRouterGuard
from sushi.core.redaction import (
    CALLMEBOT_PARAM_RE,
    REDACTED,
    install_root_redaction_filter,
    redact_secrets,
)

if TYPE_CHECKING:
    from sushi.core.memory import MemoryStore

logger = logging.getLogger(__name__)

CALLMEBOT_ENDPOINT = "https://api.callmebot.com/start.php"
CALLMEBOT_MAX_CHARS = 256
_MAX_ACKED_CACHE = 2048
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_PRIVACY_GUARD = PrivacyRouterGuard()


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


@dataclass(frozen=True, slots=True)
class CallAttemptResult:
    """Result of a single urgent alert or voice-call channel dispatch."""

    tier: str
    status: str  # "sent" | "skipped" | "escalated" | "blocked_cap" | "failed"
    provider_sid: str | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class UrgentCascadeResult:
    """Combined outcome of Tier 1A (`ntfy`) + Tier 1B (`callmebot`) + optional Tier 2 scheduling."""

    alert_id: str
    ntfy: CallAttemptResult
    callmebot: CallAttemptResult
    twilio_scheduled: bool = False


class CallChannelProtocol(Protocol):
    """Protocol implemented by urgent notification/call channels."""

    async def dispatch(self, alert_id: str, title: str, message: str) -> CallAttemptResult:
        """Send an urgent notification or call for `alert_id`."""
        ...


def _scrub_short_tg_handle(text: str, config: SushiConfig) -> str:
    tg_user = config.callmebot_telegram_user.strip()
    if tg_user and 3 <= len(tg_user) < 8:
        return re.sub(rf"(?<!\w){re.escape(tg_user)}(?!\w)", REDACTED, text)
    return text


def _scrub_callmebot_url(text: str, *, config: SushiConfig) -> str:
    scrubbed = CALLMEBOT_PARAM_RE.sub(rf"\1{REDACTED}", text)
    scrubbed = redact_secrets(
        scrubbed,
        extra_secrets=(config.callmebot_telegram_user,) if config.callmebot_telegram_user else (),
        config=config,
    )
    return _scrub_short_tg_handle(scrubbed, config)


def sanitize_callmebot_message(message: str, *, config: SushiConfig) -> str:
    """Redact secrets, PII, handles, and URLs, and enforce `<= 256` char CallMeBot cap."""
    redacted = redact_secrets(
        message,
        extra_secrets=(config.callmebot_telegram_user,) if config.callmebot_telegram_user else (),
        config=config,
    )
    redacted = _scrub_short_tg_handle(redacted, config)
    redacted = _PRIVACY_GUARD.scan_text(redacted).redacted_text
    no_urls = _URL_RE.sub("[URL]", redacted)
    normalized = " ".join(no_urls.split()).strip()
    if not normalized:
        normalized = "Sushi urgent alert requires your attention."
    if len(normalized) <= CALLMEBOT_MAX_CHARS:
        return normalized
    return normalized[: CALLMEBOT_MAX_CHARS - 3].rstrip() + "..."


def build_approval_twiml(alert_id: str, *, summary: str, gather_url: str) -> str:
    """Build valid XML TwiML with `<Say>` + `<Gather numDigits="1">` for interactive approval."""
    safe_summary = xml_escape(" ".join(summary.split())[:240] or f"Alert {alert_id}")
    safe_action = xml_quoteattr(gather_url)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f"<Say voice=\"alice\">Project Sushi urgent alert. {safe_summary}</Say>"
        f'<Gather numDigits="1" action={safe_action} method="POST" timeout="15">'
        "<Say voice=\"alice\">Press 1 to approve, or 2 to abort.</Say>"
        "</Gather>"
        "<Say voice=\"alice\">No response received. Failing closed.</Say>"
        "</Response>"
    )


def build_gather_response_twiml(digits: str, *, alert_id: str) -> tuple[str, str]:
    """Return `(decision_status, twiml_xml)` for a Twilio `<Gather>` digit callback."""
    clean_digit = digits.strip()
    if clean_digit == "1":
        return (
            "acknowledged",
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response><Say voice=\"alice\">Action approved. Thank you.</Say></Response>",
        )
    if clean_digit == "2":
        return (
            "aborted",
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response><Say voice=\"alice\">Action aborted. Nothing executed.</Say></Response>",
        )
    safe_id = xml_escape(alert_id)
    return (
        "invalid_digit",
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Response><Say voice=\"alice\">Invalid input for alert {safe_id}. "
        "Action remains paused.</Say></Response>",
    )


def verify_twilio_signature(
    url: str,
    params: Mapping[str, str],
    signature: str,
    auth_token: str,
) -> bool:
    """Verify `X-Twilio-Signature` HMAC-SHA1 in constant time using `hmac.compare_digest`."""
    clean_sig = signature.strip()
    clean_token = auth_token.strip()
    if not url or not clean_sig or not clean_token:
        return False
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest = hmac.new(clean_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(clean_sig, expected)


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


class UrgentCallCascade:
    """3-Tier +91-compliant urgent cascade: ntfy P5 + CallMeBot Telegram -> 60s Twilio Voice."""

    def __init__(
        self,
        config: SushiConfig,
        *,
        memory: MemoryStore | None = None,
        client: httpx.AsyncClient | None = None,
        on_status: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._config = config
        self._memory = memory
        install_root_redaction_filter(config)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=15.0)
        self._on_status = on_status
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._sleep = sleep_fn or asyncio.sleep
        self._escalation_tasks: dict[str, asyncio.Task[None]] = {}
        self._acked_alerts: OrderedDict[str, None] = OrderedDict()

    def _mark_acked_cache(self, alert_id: str) -> None:
        self._acked_alerts[alert_id] = None
        self._acked_alerts.move_to_end(alert_id)
        while len(self._acked_alerts) > _MAX_ACKED_CACHE:
            self._acked_alerts.popitem(last=False)

    @property
    def twilio_configured(self) -> bool:
        """Return True when all four Twilio credentials/numbers are non-empty."""
        cfg = self._config
        return bool(
            cfg.twilio_account_sid.strip()
            and cfg.twilio_auth_token.strip()
            and cfg.twilio_from_number.strip()
            and cfg.twilio_to_number.strip()
        )

    async def _emit_status(self, alert_id: str, tier: str, status: str) -> None:
        if self._on_status is None:
            return
        payload = {
            "type": "urgent_call_status",
            "alert_id": alert_id,
            "tier": tier,
            "status": status,
        }
        try:
            res = self._on_status(payload)
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.exception(
                "urgent_cascade.emit_status_failed alert_id=%s tier=%s", alert_id, tier
            )

    def _record(
        self,
        *,
        alert_id: str,
        tier: str,
        status: str,
        provider_sid: str | None = None,
    ) -> None:
        if self._memory is not None:
            self._memory.record_urgent_call(
                alert_id=alert_id,
                tier=tier,
                status=status,
                provider_sid=provider_sid,
                created_at=self._now().astimezone(UTC).isoformat(),
            )

    async def _dispatch_ntfy(
        self,
        *,
        alert_id: str,
        title: str,
        message: str,
        click_url: str | None,
    ) -> CallAttemptResult:
        try:
            res = await send_urgent_alert(
                self._config,
                title=title,
                message=redact_secrets(message, config=self._config),
                click_url=click_url,
                client=self._client,
            )
        except AlertDeliveryError as exc:
            self._record(alert_id=alert_id, tier="ntfy", status="failed")
            await self._emit_status(alert_id, "ntfy", "failed")
            return CallAttemptResult(tier="ntfy", status="failed", detail=exc.reason)

        if isinstance(res, AlertSkipped):
            return CallAttemptResult(tier="ntfy", status="skipped", detail=res.reason)
        self._record(alert_id=alert_id, tier="ntfy", status="sent")
        await self._emit_status(alert_id, "ntfy", "sent")
        return CallAttemptResult(tier="ntfy", status="sent")

    async def _dispatch_callmebot(
        self,
        *,
        alert_id: str,
        title: str,
        message: str,
    ) -> CallAttemptResult:
        tg_user = self._config.callmebot_telegram_user.strip()
        if not tg_user:
            return CallAttemptResult(
                tier="callmebot", status="skipped", detail="CALLMEBOT_TELEGRAM_USER unset"
            )

        clean_text = sanitize_callmebot_message(f"{title}: {message}", config=self._config)
        params = {
            "user": tg_user,
            "text": clean_text,
            "lang": "en-US-Standard-B",
            "rpt": "2",
        }
        try:
            response = await self._client.get(
                CALLMEBOT_ENDPOINT,
                params=params,
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            safe_err = _scrub_callmebot_url(f"{type(exc).__name__}: {exc}", config=self._config)
            logger.error("urgent_cascade.callmebot_transport_failed err=%s", safe_err)
            self._record(alert_id=alert_id, tier="callmebot", status="failed")
            await self._emit_status(alert_id, "callmebot", "failed")
            return CallAttemptResult(tier="callmebot", status="failed", detail=safe_err)

        if response.status_code >= 400:
            safe_err = _scrub_callmebot_url(
                response.text[:160].strip() or f"HTTP {response.status_code}",
                config=self._config,
            )
            logger.error(
                "urgent_cascade.callmebot_http_failed status=%s err=%s",
                response.status_code,
                safe_err,
            )
            self._record(alert_id=alert_id, tier="callmebot", status="failed")
            await self._emit_status(alert_id, "callmebot", "failed")
            return CallAttemptResult(tier="callmebot", status="failed", detail=safe_err)

        self._record(alert_id=alert_id, tier="callmebot", status="sent")
        await self._emit_status(alert_id, "callmebot", "sent")
        return CallAttemptResult(tier="callmebot", status="sent")

    def _validate_twilio_numbers(self) -> tuple[str, str]:
        from_num = self._config.twilio_from_number.strip()
        to_num = self._config.twilio_to_number.strip()
        if is_indian_sender_number(from_num):
            raise ValueError(
                "TWILIO_FROM_NUMBER cannot start with +91 (Twilio India sender block; "
                "use an international e.g. US +1 caller ID)."
            )
        if not from_num or not to_num:
            raise ValueError("TWILIO_FROM_NUMBER and TWILIO_TO_NUMBER must be configured.")
        return from_num, to_num

    def _check_twilio_rate_limits(self) -> str | None:
        if self._memory is None:
            return None
        now = self._now()
        hour_ago = (now - timedelta(hours=1)).astimezone(UTC).isoformat()
        day_ago = (now - timedelta(hours=24)).astimezone(UTC).isoformat()
        hourly = self._memory.count_urgent_calls(
            "twilio", since_iso=hour_ago, statuses=("sent", "escalated")
        )
        if hourly >= self._config.twilio_max_per_hour:
            return f"Hourly Twilio cap reached ({hourly}/{self._config.twilio_max_per_hour})"
        daily = self._memory.count_urgent_calls(
            "twilio", since_iso=day_ago, statuses=("sent", "escalated")
        )
        if daily >= self._config.twilio_max_per_day:
            return f"Daily Twilio cap reached ({daily}/{self._config.twilio_max_per_day})"
        return None

    async def trigger_twilio_call(
        self,
        *,
        alert_id: str,
        title: str,
        message: str,
    ) -> CallAttemptResult:
        """Place a Tier 2 Twilio Programmable Voice call with +91 From guard & rate limits."""
        if not self.twilio_configured:
            return CallAttemptResult(tier="twilio", status="skipped", detail="Twilio unset")

        from_num, to_num = self._validate_twilio_numbers()

        cap_reason = self._check_twilio_rate_limits()
        if cap_reason is not None:
            logger.warning(
                "urgent_cascade.twilio_rate_limited alert_id=%s reason=%s",
                alert_id,
                cap_reason,
            )
            self._record(alert_id=alert_id, tier="twilio", status="blocked_cap")
            await self._emit_status(alert_id, "twilio", "blocked_cap")
            return CallAttemptResult(tier="twilio", status="blocked_cap", detail=cap_reason)

        sid = self._config.twilio_account_sid.strip()
        token = self._config.twilio_auth_token.strip()
        base_url = self._config.public_base_url.strip().rstrip("/") or (
            f"http://{self._config.host}:{self._config.port}"
        )
        safe_aid = quote(alert_id, safe="")
        twiml_url = f"{base_url}/api/twilio/twiml?alert_id={safe_aid}"
        gather_url = f"{base_url}/api/twilio/gather?alert_id={safe_aid}"
        form_data: dict[str, str] = {
            "To": to_num,
            "From": from_num,
            "Url": twiml_url,
            "Method": "POST",
        }
        if not self._config.public_base_url.strip():
            # Include inline TwiML fallback when no public HTTPS callback base URL is configured
            form_data["Twiml"] = build_approval_twiml(
                alert_id,
                summary=sanitize_callmebot_message(f"{title}: {message}", config=self._config),
                gather_url=gather_url,
            )

        endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
        try:
            response = await self._client.post(
                endpoint,
                data=form_data,
                auth=(sid, token),
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            safe_err = redact_secrets(f"{type(exc).__name__}: {exc}", config=self._config)
            logger.error(
                "urgent_cascade.twilio_transport_failed alert_id=%s err=%s",
                alert_id,
                safe_err,
            )
            self._record(alert_id=alert_id, tier="twilio", status="failed")
            await self._emit_status(alert_id, "twilio", "failed")
            return CallAttemptResult(tier="twilio", status="failed", detail=safe_err)

        if response.status_code >= 400:
            safe_err = redact_secrets(
                response.text[:160].strip() or f"HTTP {response.status_code}",
                config=self._config,
            )
            logger.error(
                "urgent_cascade.twilio_http_failed alert_id=%s status=%s err=%s",
                alert_id,
                response.status_code,
                safe_err,
            )
            self._record(alert_id=alert_id, tier="twilio", status="failed")
            await self._emit_status(alert_id, "twilio", "failed")
            return CallAttemptResult(tier="twilio", status="failed", detail=safe_err)

        call_sid: str | None = None
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("sid"):
                call_sid = str(payload["sid"])
        except ValueError:
            call_sid = None

        self._record(
            alert_id=alert_id,
            tier="twilio",
            status="escalated",
            provider_sid=call_sid,
        )
        await self._emit_status(alert_id, "twilio", "escalated")
        return CallAttemptResult(
            tier="twilio", status="escalated", provider_sid=call_sid
        )

    def _is_acknowledged(self, alert_id: str) -> bool:
        if alert_id in self._acked_alerts:
            return True
        return bool(self._memory is not None and self._memory.is_alert_acknowledged(alert_id))

    async def _escalation_worker(self, *, alert_id: str, title: str, message: str) -> None:
        try:
            await self._sleep(self._config.alert_escalation_s)
            if self._is_acknowledged(alert_id):
                return
            await self.trigger_twilio_call(alert_id=alert_id, title=title, message=message)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.exception(
                "urgent_cascade.escalation_failed alert_id=%s err=%s",
                alert_id,
                redact_secrets(str(exc), config=self._config),
            )
        finally:
            self._escalation_tasks.pop(alert_id, None)

    async def dispatch_urgent(
        self,
        *,
        alert_id: str | None = None,
        title: str,
        message: str,
        click_url: str | None = None,
        escalate: bool = True,
    ) -> UrgentCascadeResult:
        """Fire Tier 1A (`ntfy`) + Tier 1B (`callmebot`) concurrently; schedule Tier 2."""
        aid = alert_id or str(uuid.uuid4())
        ntfy_res, cb_res = await asyncio.gather(
            self._dispatch_ntfy(
                alert_id=aid,
                title=title,
                message=message,
                click_url=click_url,
            ),
            self._dispatch_callmebot(alert_id=aid, title=title, message=message),
        )

        scheduled = False
        if escalate and self.twilio_configured and not self._is_acknowledged(aid):
            # Validate +91 fail-closed before scheduling background escalation
            try:
                self._validate_twilio_numbers()
            except ValueError as exc:
                safe_err = redact_secrets(str(exc), config=self._config)
                logger.warning(
                    "urgent_cascade.twilio_invalid_config alert_id=%s err=%s",
                    aid,
                    safe_err,
                )
                self._record(alert_id=aid, tier="twilio", status="failed")
                await self._emit_status(aid, "twilio", "failed")
            else:
                prev = self._escalation_tasks.pop(aid, None)
                if prev is not None and not prev.done():
                    prev.cancel()
                task = asyncio.create_task(
                    self._escalation_worker(alert_id=aid, title=title, message=message),
                    name=f"urgent-escalation-{aid[:8]}",
                )
                self._escalation_tasks[aid] = task
                scheduled = True

        return UrgentCascadeResult(
            alert_id=aid,
            ntfy=ntfy_res,
            callmebot=cb_res,
            twilio_scheduled=scheduled,
        )

    async def acknowledge(self, alert_id: str, *, tier: str = "pwa") -> bool:
        """Acknowledge `alert_id`, cancelling any pending 60s Tier 2 Twilio escalation."""
        self._mark_acked_cache(alert_id)
        task = self._escalation_tasks.pop(alert_id, None)
        cancelled = False
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            cancelled = True
        if self._memory is not None:
            self._memory.acknowledge_alert(
                alert_id,
                tier=tier,
                created_at=self._now().astimezone(UTC).isoformat(),
            )
        await self._emit_status(alert_id, tier, "acknowledged")
        return cancelled or (
            self._memory is not None and self._memory.is_alert_acknowledged(alert_id)
        )

    async def aclose(self) -> None:
        """Cancel all active escalation timers and close the owned HTTP client."""
        tasks = list(self._escalation_tasks.values())
        self._escalation_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._owns_client:
            await self._client.aclose()
