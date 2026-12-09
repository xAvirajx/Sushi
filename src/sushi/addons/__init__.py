"""Strictly lazy-imported Phase 9 opt-in add-ons (`0.00 MB` idle RSS when disabled)."""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "BodyToBrainFallback": ("sushi.addons.split_rpc", "BodyToBrainFallback"),
    "SplitAuthError": ("sushi.addons.split_rpc", "SplitAuthError"),
    "SplitBodyClient": ("sushi.addons.split_rpc", "SplitBodyClient"),
    "SplitBodyOfflineError": ("sushi.addons.split_rpc", "SplitBodyOfflineError"),
    "SplitMethodForbiddenError": ("sushi.addons.split_rpc", "SplitMethodForbiddenError"),
    "SplitOutboxFullError": ("sushi.addons.split_rpc", "SplitOutboxFullError"),
    "SplitRpcDispatcher": ("sushi.addons.split_rpc", "SplitRpcDispatcher"),
    "SplitRpcError": ("sushi.addons.split_rpc", "SplitRpcError"),
    "SplitRpcMethod": ("sushi.addons.split_rpc", "SplitRpcMethod"),
    "SplitRpcRequest": ("sushi.addons.split_rpc", "SplitRpcRequest"),
    "SplitRpcResponse": ("sushi.addons.split_rpc", "SplitRpcResponse"),
    "is_tailscale_or_loopback_ip": ("sushi.addons.split_rpc", "is_tailscale_or_loopback_ip"),
    "verify_split_rpc_auth": ("sushi.addons.split_rpc", "verify_split_rpc_auth"),
    "AgentPlatformWhatsAppTransport": (
        "sushi.addons.whatsapp",
        "AgentPlatformWhatsAppTransport",
    ),
    "MetaCloudApiTransport": ("sushi.addons.whatsapp", "MetaCloudApiTransport"),
    "WhatsAppError": ("sushi.addons.whatsapp", "WhatsAppError"),
    "WhatsAppInboundEvent": ("sushi.addons.whatsapp", "WhatsAppInboundEvent"),
    "WhatsAppRouteUnavailableError": (
        "sushi.addons.whatsapp",
        "WhatsAppRouteUnavailableError",
    ),
    "WhatsAppSenderForbiddenError": (
        "sushi.addons.whatsapp",
        "WhatsAppSenderForbiddenError",
    ),
    "WhatsAppService": ("sushi.addons.whatsapp", "WhatsAppService"),
    "WhatsAppSignatureError": ("sushi.addons.whatsapp", "WhatsAppSignatureError"),
    "WhatsAppTransportProtocol": ("sushi.addons.whatsapp", "WhatsAppTransportProtocol"),
    "verify_meta_webhook_signature": (
        "sushi.addons.whatsapp",
        "verify_meta_webhook_signature",
    ),
    "verify_webhook_challenge": ("sushi.addons.whatsapp", "verify_webhook_challenge"),
    "GestureCameraUnavailableError": (
        "sushi.addons.webcam_gestures",
        "GestureCameraUnavailableError",
    ),
    "GestureDependencyMissingError": (
        "sushi.addons.webcam_gestures",
        "GestureDependencyMissingError",
    ),
    "GestureError": ("sushi.addons.webcam_gestures", "GestureError"),
    "GestureProtocol": ("sushi.addons.webcam_gestures", "GestureProtocol"),
    "GestureTimeoutShutoffError": (
        "sushi.addons.webcam_gestures",
        "GestureTimeoutShutoffError",
    ),
    "GestureType": ("sushi.addons.webcam_gestures", "GestureType"),
    "WebcamGestureController": ("sushi.addons.webcam_gestures", "WebcamGestureController"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module 'sushi.addons' has no attribute {name!r}")
    mod_name, attr_name = target
    mod = importlib.import_module(mod_name)
    return getattr(mod, attr_name)
