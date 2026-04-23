from __future__ import annotations

from dataclasses import dataclass

from hermes.models import CardInfo, TicketInfo


def format_card_name(ticket: TicketInfo) -> str:
    """Format card name as '[#ID] Subject'."""
    return f"[#{ticket.id}] {ticket.subject}"


@dataclass
class MatchResult:
    matched: list[tuple[TicketInfo, CardInfo]]


def match_tickets_to_cards(
    tickets: list[TicketInfo],
    cards: list[CardInfo],
) -> MatchResult:
    """Match tickets to cards by [#ID] prefix.

    Cards without a [#ID] prefix are ignored (not managed by hermes).
    """
    managed_cards = {c.ticket_id: c for c in cards if c.ticket_id is not None}

    matched = []
    for ticket in tickets:
        card = managed_cards.get(ticket.id)
        if card:
            matched.append((ticket, card))

    return MatchResult(matched=matched)
