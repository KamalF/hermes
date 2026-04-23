from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

from redminelib import Redmine
from redminelib.exceptions import ResourceNotFoundError

from hermes.models import TicketInfo

logger = logging.getLogger(__name__)


class RedmineClient:
    def __init__(self, url: str, api_key: str, bot_user_id: int, users_file: str = "redmine_users.json") -> None:
        self._redmine = Redmine(url, key=api_key)
        self._bot_user_id = bot_user_id
        self._tester_field_id: int | None = None
        self._status_cache: dict[str, int] | None = None
        try:
            with open(users_file) as f:
                self._user_id_cache: dict[str, int] = json.load(f)
            logger.info("Loaded %d Redmine users from %s", len(self._user_id_cache), users_file)
        except FileNotFoundError:
            self._user_id_cache = {}
            logger.warning("Redmine users file %r not found, user lookup may fail", users_file)
        # Pre-populate the reverse cache (user_id -> email) from the file so that
        # assignee emails are resolved even when the bot lacks admin rights on /users/.
        self._user_email_cache: dict[int, str | None] = {
            uid: email for email, uid in self._user_id_cache.items()
        }

    def fetch_ticket(self, ticket_id: int, lookback_minutes: int) -> TicketInfo | None:
        """Fetch a single ticket by ID with journal analysis."""
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=lookback_minutes)
        try:
            issue = self._redmine.issue.get(ticket_id, include=["journals"])
            return self._build_ticket_info(issue, cutoff)
        except ResourceNotFoundError:
            logger.debug("Issue %d not found in Redmine", ticket_id)
            return None
        except Exception:
            logger.exception("Failed to fetch issue %d", ticket_id)
            return None

    def _get_user_email(self, user_id: int) -> str | None:
        """Fetch a user's email by ID, with caching."""
        if user_id in self._user_email_cache:
            return self._user_email_cache[user_id]
        try:
            user = self._redmine.user.get(user_id)
            email = getattr(user, "mail", None)
        except Exception:
            logger.debug("Could not fetch email for user %d", user_id)
            email = None
        self._user_email_cache[user_id] = email
        if email:
            self._user_id_cache[email] = user_id
        return email

    def _build_ticket_info(self, issue: object, cutoff: datetime) -> TicketInfo:
        """Build a TicketInfo from a Redmine issue object."""
        assignee_email = None
        if hasattr(issue, "assigned_to"):
            assignee_email = self._get_user_email(issue.assigned_to.id)

        tester_email = self._get_user_custom_field_email(issue, "Tester")
        last_human = self._find_last_human_change(issue, cutoff)
        gerrit_review_url = self._get_text_custom_field(issue, "Gerrit Review")

        return TicketInfo(
            id=issue.id,
            subject=str(issue.subject),
            status_name=str(issue.status.name),
            assignee_email=assignee_email,
            tester_email=tester_email,
            last_human_change=last_human,
            gerrit_review_url=gerrit_review_url,
        )

    def _get_user_custom_field_email(self, issue: object, field_name: str) -> str | None:
        """Extract an email from a user-type custom field by name."""
        for cf in getattr(issue, "custom_fields", []):
            if cf.name == field_name:
                # Opportunistically cache the field ID so we can update it later
                # without needing admin access to custom_field.all().
                if self._tester_field_id is None and field_name == "Tester":
                    self._tester_field_id = cf.id
                value = getattr(cf, "value", None)
                if not value:
                    return None
                return self._get_user_email(int(value))
        return None

    def _get_text_custom_field(self, issue: object, field_name: str) -> str | None:
        """Extract a raw text/URL value from a custom field by name."""
        for cf in getattr(issue, "custom_fields", []):
            if cf.name == field_name:
                value = getattr(cf, "value", None)
                return str(value) if value else None
        return None

    def _find_last_human_change(self, issue: object, cutoff: datetime) -> float | None:
        """Find the timestamp of the most recent human journal entry within cutoff."""
        journals = getattr(issue, "journals", [])

        for journal in reversed(journals):
            user_id = getattr(journal, "user", None)
            if user_id is None:
                continue
            if hasattr(user_id, "id"):
                user_id = user_id.id

            created = getattr(journal, "created_on", None)
            if created is None:
                continue

            if isinstance(created, str):
                created = datetime.fromisoformat(created)
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)

            if created < cutoff:
                continue

            if user_id != self._bot_user_id:
                # Journals are reversed (newest first), so first match is the most recent
                return created.timestamp()

        return None

    # Sentinel meaning "do not include this field in the update"
    _UNCHANGED = object()

    def update_ticket(
        self,
        issue_id: int,
        *,
        status_id: int | None = _UNCHANGED,
        assignee_id: int | None = _UNCHANGED,     # None = clear, int = set
        tester_user_id: int | None = _UNCHANGED,  # None = clear, int = set
        note: str | None = None,
    ) -> None:
        """Apply all changes to a Redmine issue in a single API call."""
        kwargs: dict = {}
        if status_id is not self._UNCHANGED:
            kwargs["status_id"] = status_id
        if assignee_id is not self._UNCHANGED:
            kwargs["assigned_to_id"] = assignee_id or ""
        if tester_user_id is not self._UNCHANGED:
            tester_field_id = self._get_tester_field_id()
            if tester_field_id is not None:
                kwargs["custom_fields"] = [
                    {"id": tester_field_id, "value": str(tester_user_id) if tester_user_id else ""}
                ]
            else:
                logger.warning("Tester field ID unknown — skipping tester update for issue %d", issue_id)
        if note:
            kwargs["notes"] = note
        if kwargs:
            self._redmine.issue.update(issue_id, **kwargs)

    def _get_tester_field_id(self) -> int | None:
        """Return the cached custom field ID for 'Tester', or None if not yet seen."""
        return self._tester_field_id

    def get_user_id_by_email(self, email: str) -> int | None:
        """Look up a Redmine user ID by email address.

        Uses the reverse cache built from ticket assignee/tester lookups. Falls back
        to the admin-only /users API, which may return 403 for non-admin bots.
        """
        if email in self._user_id_cache:
            return self._user_id_cache[email]
        try:
            users = self._redmine.user.filter(name=email)
            for u in users:
                if getattr(u, "mail", None) == email:
                    self._user_id_cache[email] = u.id
                    return u.id
        except Exception:
            logger.debug("Could not look up Redmine user by email %s", email)
        return None

    def get_status_id_by_name(self, name: str) -> int | None:
        """Look up a Redmine status ID by name (cached after first call).

        Supports prefix matching: a Planka list named "In progress (Today)"
        will match the Redmine status "In progress".
        """
        if self._status_cache is None:
            self._status_cache = {
                status.name.lower(): status.id
                for status in self._redmine.issue_status.all()
            }
        name_lower = name.lower()
        if name_lower in self._status_cache:
            return self._status_cache[name_lower]
        # Prefix match: find the longest Redmine status whose name is a prefix of name
        best_id = None
        best_len = 0
        for status_name, status_id in self._status_cache.items():
            if name_lower.startswith(status_name) and len(status_name) > best_len:
                best_id = status_id
                best_len = len(status_name)
        return best_id
