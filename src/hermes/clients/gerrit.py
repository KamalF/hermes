from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from hermes.models import GerritInfo

logger = logging.getLogger(__name__)

_CHANGE_ID_RE = re.compile(r"/\+/(\d+)")


def _aggregate_reviewer_emails(details: list[dict]) -> list[str]:
    """Collect unique reviewer emails from voters and commenters across all details."""
    seen: dict[str, None] = {}
    for detail in details:
        # Source 1: voters (non-zero value)
        for label_data in detail.get("labels", {}).values():
            for entry in label_data.get("all", []):
                if entry.get("value", 0) != 0:
                    email = entry.get("email")
                    if email is not None:
                        seen[email] = None
        # Source 2: commenters
        for msg in detail.get("messages", []):
            email = msg.get("author", {}).get("email")
            if email is not None:
                seen[email] = None
    return list(seen.keys())


def _aggregate_labels(details: list[dict], label_names: list[str]) -> dict[str, str]:
    """Aggregate label votes across all open changes; worst-case (min) wins.

    A '?' suffix is appended when at least one change has no votes for that
    label, indicating some patches are still pending review.
    """
    result: dict[str, str] = {}
    for label_name in label_names:
        values: list[int] = []
        any_pending = False
        for detail in details:
            labels_dict = detail.get("labels", {})
            if label_name not in labels_dict:
                continue  # label not applicable to this change
            label_data = labels_dict[label_name]
            votes = [e.get("value", 0) for e in label_data.get("all", []) if e.get("value", 0) != 0]
            if votes:
                values.extend(votes)
            else:
                any_pending = True
        if values:
            agg = min(values)
            label_str = f"+{agg}" if agg > 0 else str(agg)
            result[label_name] = label_str + ("?" if any_pending else "")
        elif any_pending:
            result[label_name] = "?"
    return result


class GerritClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        http_password: str,
        ssl_verify: str | bool = True,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self._base_url,
            auth=(username, http_password),
            timeout=30.0,
            verify=ssl_verify,
        )

    def _get(self, path: str, params=None) -> Any:
        resp = self._http.get(path, params=params)
        resp.raise_for_status()
        text = resp.text
        # Strip Gerrit XSSI prefix
        if text.startswith(")]}'\n"):
            text = text[5:]
        elif text.startswith(")]}'"):
            text = text[4:]
        return json.loads(text)

    @staticmethod
    def extract_change_number(gerrit_url: str) -> int | None:
        m = _CHANGE_ID_RE.search(gerrit_url)
        return int(m.group(1)) if m else None

    def get_change_detail(self, change_number: int) -> dict:
        return self._get(
            f"/a/changes/{change_number}/detail",
            params={"o": ["DETAILED_LABELS", "DETAILED_ACCOUNTS", "MESSAGES"]},
        )

    def search_changes_for_ticket(self, ticket_id: int) -> list[dict]:
        """Search for all changes whose commit message references the ticket ID."""
        result = self._get(
            "/a/changes/",
            params={"q": f'tr:"{ticket_id}"', "o": ["DETAILED_LABELS", "DETAILED_ACCOUNTS", "MESSAGES"]},
        )
        return result if isinstance(result, list) else []

    def fetch_gerrit_info(
        self, gerrit_url: str, ticket_id: int, label_names: list[str]
    ) -> GerritInfo | None:
        if self.extract_change_number(gerrit_url) is None:
            return None

        try:
            all_changes = self.search_changes_for_ticket(ticket_id)
        except Exception:
            logger.exception("Failed to search Gerrit changes for ticket #%d", ticket_id)
            all_changes = []

        # Filter out abandoned changes
        non_abandoned = [c for c in all_changes if c.get("status") != "ABANDONED"]

        if not non_abandoned:
            # Fallback: fetch the primary change from the URL directly
            change_number = self.extract_change_number(gerrit_url)
            try:
                primary = self.get_change_detail(change_number)
                non_abandoned = [primary]
            except Exception:
                logger.exception("Failed to fetch primary Gerrit change %d", change_number)
                return GerritInfo(reviewer_emails=[], labels={})

        open_changes = [c for c in non_abandoned if c.get("status") == "NEW"]
        open_count = len(open_changes)
        total_count = len(non_abandoned)

        # Search URL for web UI — only meaningful when there are multiple changes
        search_url = (
            f"{self._base_url}/q/tr:{ticket_id}" if total_count > 1 else None
        )

        # Reviewer emails: all non-abandoned (voters + commenters)
        reviewer_emails = _aggregate_reviewer_emails(non_abandoned)
        # Labels: open changes only (worst-case across open work)
        labels = _aggregate_labels(open_changes, label_names)

        return GerritInfo(
            reviewer_emails=reviewer_emails,
            labels=labels,
            open_count=open_count,
            total_count=total_count,
            search_url=search_url,
        )

    def close(self) -> None:
        self._http.close()
