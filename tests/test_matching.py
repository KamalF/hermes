from hermes.models import CardInfo, TicketInfo, parse_ticket_id
from hermes.sync.matching import format_card_name, match_tickets_to_cards


class TestParseTicketId:
    def test_valid_prefix(self):
        assert parse_ticket_id("[#123] Some title") == 123

    def test_valid_prefix_large_id(self):
        assert parse_ticket_id("[#99999] Title") == 99999

    def test_no_prefix(self):
        assert parse_ticket_id("Just a title") is None

    def test_prefix_without_hash(self):
        assert parse_ticket_id("[123] Title") is None

    def test_prefix_mid_string(self):
        assert parse_ticket_id("Title [#123]") is None

    def test_empty_string(self):
        assert parse_ticket_id("") is None

    def test_prefix_only(self):
        assert parse_ticket_id("[#42] ") == 42


class TestFormatCardName:
    def test_format(self):
        ticket = TicketInfo(id=42, subject="Fix the bug", status_name="New")
        assert format_card_name(ticket) == "[#42] Fix the bug"


class TestMatchTicketsToCards:
    def _ticket(self, id: int, subject: str = "T") -> TicketInfo:
        return TicketInfo(id=id, subject=subject, status_name="New")

    def _card(self, id: str, ticket_id: int | None, list_name: str = "Backlog") -> CardInfo:
        name = f"[#{ticket_id}] Title" if ticket_id else "Unmanaged card"
        return CardInfo(id=id, name=name, list_id="l1", list_name=list_name, ticket_id=ticket_id)

    def test_all_matched(self):
        tickets = [self._ticket(1), self._ticket(2)]
        cards = [self._card("c1", 1), self._card("c2", 2)]
        result = match_tickets_to_cards(tickets, cards)
        assert len(result.matched) == 2

    def test_unmatched_ticket(self):
        tickets = [self._ticket(1), self._ticket(2)]
        cards = [self._card("c1", 1)]
        result = match_tickets_to_cards(tickets, cards)
        assert len(result.matched) == 1

    def test_unmatched_card(self):
        tickets = [self._ticket(1)]
        cards = [self._card("c1", 1), self._card("c2", 2)]
        result = match_tickets_to_cards(tickets, cards)
        assert len(result.matched) == 1

    def test_unmanaged_cards_ignored(self):
        tickets = [self._ticket(1)]
        cards = [self._card("c1", 1), self._card("c_unmanaged", None)]
        result = match_tickets_to_cards(tickets, cards)
        assert len(result.matched) == 1

    def test_empty(self):
        result = match_tickets_to_cards([], [])
        assert len(result.matched) == 0
