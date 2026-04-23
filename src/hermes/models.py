from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

_TICKET_PREFIX_RE = re.compile(r"^\[#(\d+)\]\s*")


def parse_ticket_id(card_name: str) -> int | None:
    """Extract ticket ID from card name prefix like '[#123] Some title'."""
    m = _TICKET_PREFIX_RE.match(card_name)
    return int(m.group(1)) if m else None


class ChangeOrigin(Enum):
    HUMAN = "human"
    BOT = "bot"


@dataclass
class GerritInfo:
    reviewer_emails: list[str]   # unique emails: all voters + commenters across non-abandoned changes
    labels: dict[str, str]       # label name → display string, e.g. {"Code-Review": "+2"} (open changes only)
    open_count: int = 0          # number of non-abandoned, non-merged changes
    total_count: int = 0         # number of non-abandoned changes
    search_url: str | None = None  # web search URL; set when total_count > 1


@dataclass
class TicketInfo:
    id: int
    subject: str
    status_name: str
    assignee_email: str | None = None
    tester_email: str | None = None
    last_human_change: float | None = None  # timestamp of most recent human journal entry
    gerrit_review_url: str | None = None  # value of "Gerrit Review" custom field
    gerrit_info: GerritInfo | None = None


@dataclass
class CardInfo:
    id: str
    name: str
    list_id: str
    list_name: str
    list_type: str = ""  # e.g. "active", "closed", "archive", "trash"
    ticket_id: int | None = None  # parsed from [#ID] prefix
    membership_ids: dict[str, str] = field(default_factory=dict)  # user_id -> membership_id
    bot_added_member_ids: set[str] = field(default_factory=set)  # user_ids added by bot
    last_human_change: float | None = None  # timestamp of most recent human action
    moved_from_list_name: str | None = None  # for Planka→Redmine case
    description: str = ""
    last_human_actor_id: str | None = None  # Planka user_id of the last human action
