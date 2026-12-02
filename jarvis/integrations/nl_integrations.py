"""Natural-Language Parser for Integration Discovery, Status, Disconnection, and Diagnostics."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class ParsedIntegrationCommand:
    intent: str  # integrations_list | integration_health_check | integration_disconnect | integration_explain_failure | local_folder_find
    query: str = ""
    target: str = ""


def parse_integration_command(text: str) -> Optional[ParsedIntegrationCommand]:
    """Parse natural-language integration commands safely without fabricating states."""
    clean = (text or "").strip()
    if not clean:
        return None

    # 1. List / show connected integrations
    if re.search(
        r"\b(?:show|list|view|what\s+are)\s+(?:my\s+)?(?:connected\s+|installed\s+|available\s+)?integrations\b",
        clean,
        re.IGNORECASE,
    ):
        return ParsedIntegrationCommand(intent="integrations_list", query=clean)

    # 2. Check whether local service (e.g. n8n) or integration is running
    svc_match = re.search(
        r"\b(?:check\s+whether|is)\s+(?:my\s+)?(?:local\s+)?([a-z0-9_.\-\s]+?)\s+(?:service|integration)\s+(?:is\s+)?(?:running|connected|online|healthy)\b",
        clean,
        re.IGNORECASE,
    )
    if svc_match:
        target = svc_match.group(1).strip().lower()
        return ParsedIntegrationCommand(intent="integration_health_check", target=target, query=clean)

    # 3. Disconnect an integration ("Disconnect the calendar integration")
    disc_match = re.match(
        r"^(?:please\s+)?disconnect\s+(?:the\s+|my\s+)?([a-z0-9_.\-\s]+?)\s+integration\s*$",
        clean,
        re.IGNORECASE,
    )
    if disc_match:
        return ParsedIntegrationCommand(
            intent="integration_disconnect",
            target=disc_match.group(1).strip().lower(),
            query=clean,
        )

    # 4. Explain why an integration failed ("Why did the email integration fail?")
    fail_match = re.search(
        r"\bwhy\s+did\s+(?:the\s+|my\s+)?([a-z0-9_.\-\s]+?)\s+integration\s+fail\b",
        clean,
        re.IGNORECASE,
    )
    if fail_match:
        return ParsedIntegrationCommand(
            intent="integration_explain_failure",
            target=fail_match.group(1).strip().lower(),
            query=clean,
        )

    # 5. Find report/files in project folder ("Find the latest report in my project folder")
    find_match = re.search(
        r"\bfind\s+(?:the\s+latest\s+)?([a-zA-Z0-9_.-]+)\s+in\s+(?:my\s+)?(?:project\s+|workspace\s+)?folder\b",
        clean,
        re.IGNORECASE,
    )
    if find_match:
        return ParsedIntegrationCommand(
            intent="local_folder_find",
            target=find_match.group(1).strip(),
            query=clean,
        )

    return None
