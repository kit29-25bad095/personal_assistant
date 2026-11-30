"""Lightweight, resilient n8n client for local desktop automation."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger("jarvis.integrations.n8n")


@dataclass
class N8nResult:
    """Outcome of an n8n webhook dispatch."""

    success: bool
    task_id: Optional[int] = None
    correlation_id: str = ""
    status_code: Optional[int] = None
    response_data: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None


class N8nClient:
    """Dispatches asynchronous task triggers to a locally hosted n8n instance."""

    def __init__(
        self,
        base_url: str = "http://localhost:5678",
        webhook_secret: Optional[str] = None,
        timeout_seconds: float = 3.0,
        enabled: bool = False,
    ) -> None:
        self.base_url = (base_url or "http://localhost:5678").rstrip("/")
        self.webhook_secret = webhook_secret
        self.timeout_seconds = timeout_seconds
        self.enabled = enabled

    def is_reachable(self) -> bool:
        """Probe n8n server with a short timeout to check availability."""
        if not self.enabled:
            return False
        try:
            resp = requests.get(
                f"{self.base_url}/healthz",
                timeout=min(self.timeout_seconds, 1.5),
            )
            return resp.status_code in (200, 401, 403)
        except Exception:
            return False

    def trigger_reminder_workflow(
        self,
        task_id: int,
        message: str,
        remind_at_iso: str,
        correlation_id: Optional[str] = None,
        extra_data: Optional[Dict[str, Any]] = None,
    ) -> N8nResult:
        """Post a reminder task to the n8n scheduling webhook."""
        corr_id = correlation_id or str(uuid.uuid4())

        if not self.enabled:
            return N8nResult(
                success=False,
                task_id=task_id,
                correlation_id=corr_id,
                error="n8n integration is disabled",
            )

        payload = {
            "task_id": task_id,
            "correlation_id": corr_id,
            "message": message,
            "remind_at": remind_at_iso,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "notification_channel": "desktop_hud_and_voice",
            "extra": extra_data or {},
        }

        headers = {
            "Content-Type": "application/json",
            "X-Correlation-ID": corr_id,
        }
        if self.webhook_secret:
            headers["X-JARVIS-Secret"] = self.webhook_secret

        endpoint = f"{self.base_url}/webhook/jarvis-reminder"

        try:
            resp = requests.post(
                endpoint,
                json=payload,
                headers=headers,
                timeout=self.timeout_seconds,
            )
            if resp.status_code in (200, 201, 202):
                try:
                    data = resp.json()
                except Exception:
                    data = {"raw": resp.text}
                logger.info(f"n8n webhook delivered successfully (correlation_id={corr_id})")
                return N8nResult(
                    success=True,
                    task_id=task_id,
                    correlation_id=corr_id,
                    status_code=resp.status_code,
                    response_data=data,
                )
            else:
                err_msg = f"n8n returned status code {resp.status_code}: {resp.text[:200]}"
                logger.warning(err_msg)
                return N8nResult(
                    success=False,
                    task_id=task_id,
                    correlation_id=corr_id,
                    status_code=resp.status_code,
                    error=err_msg,
                )
        except requests.exceptions.Timeout:
            err = f"n8n webhook timed out after {self.timeout_seconds}s"
            logger.warning(err)
            return N8nResult(
                success=False,
                task_id=task_id,
                correlation_id=corr_id,
                error=err,
            )
        except requests.exceptions.ConnectionError:
            err = f"Could not connect to n8n at {self.base_url} (Connection Refused)"
            logger.debug(err)
            return N8nResult(
                success=False,
                task_id=task_id,
                correlation_id=corr_id,
                error=err,
            )
        except Exception as exc:
            err = f"n8n webhook error: {exc}"
            logger.warning(err)
            return N8nResult(
                success=False,
                task_id=task_id,
                correlation_id=corr_id,
                error=err,
            )
