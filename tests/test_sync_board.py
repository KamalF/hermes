"""Integration-style test that wires _sync_board end-to-end with mocked clients."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, mock_open, patch

from hermes.clients.planka import PlankaBoard
from hermes.models import CardInfo, TicketInfo

REDMINE_URL = "http://r"
PLANKA_URL = "http://p"


def _desc(ticket_id: int) -> str:
    return f"[#{ticket_id}]({REDMINE_URL}/issues/{ticket_id})"


class TestSyncBoardIntegration:
    def _make_engine(self):
        with (
            patch("hermes.sync.engine.PlankaClient"),
            patch("hermes.sync.engine.RedmineClient"),
            patch("builtins.open", mock_open(read_data="{}")),
        ):
            from hermes.sync.engine import SyncEngine

            settings = MagicMock()
            settings.cron_interval_minutes = 5
            settings.planka_bot_user_id = "bot123"
            settings.redmine_url = REDMINE_URL
            settings.planka_url = PLANKA_URL
            settings.gerrit_url = None
            engine = SyncEngine(settings)
            return engine

    def _board(self, cards, lists=None):
        return PlankaBoard(
            id="b1",
            name="Test Board",
            lists=lists or {"l1": "Backlog", "l2": "Doing"},
            cards=cards,
            users={},
            user_display_names={},
        )

    def test_full_sync_board_redmine_to_planka(self):
        """End-to-end: ticket changed by human on Redmine → card updated on Planka."""
        engine = self._make_engine()
        engine._planka_users = {"alice@example.com": "u1"}

        board = self._board([
            CardInfo(
                id="c1",
                name="[#42] Old title",
                list_id="l1",
                list_name="Backlog",
                ticket_id=42,
                description=_desc(42),
            ),
        ])
        engine._planka.fetch_board.return_value = board

        ticket = TicketInfo(
            id=42,
            subject="New title",
            status_name="Doing",
            assignee_email="alice@example.com",
            last_human_change=datetime.now(tz=UTC).timestamp(),
        )
        engine._redmine.fetch_ticket.return_value = ticket
        engine._planka.fetch_card_actions.return_value = []

        engine._sync_board("b1")

        engine._planka.update_card.assert_called_once_with(
            "c1", listId="l2", name="[#42] New title"
        )
        engine._planka.add_card_membership.assert_called_once_with("c1", "u1")

    def test_full_sync_board_planka_to_redmine(self):
        """End-to-end: card moved by human on Planka → status written to Redmine."""
        engine = self._make_engine()
        engine._planka_users = {}

        recent_ts = (datetime.now(tz=UTC) - timedelta(minutes=1)).isoformat()

        board = self._board([
            CardInfo(
                id="c1",
                name="[#42] Title",
                list_id="l2",
                list_name="Doing",
                ticket_id=42,
                description=_desc(42),
            ),
        ])
        engine._planka.fetch_board.return_value = board

        ticket = TicketInfo(id=42, subject="Title", status_name="Backlog")
        engine._redmine.fetch_ticket.return_value = ticket

        engine._planka.fetch_card_actions.return_value = [
            {
                "userId": "human1",
                "createdAt": recent_ts,
                "type": "moveCard",
                "data": {"fromList": {"name": "Backlog"}},
            },
        ]
        engine._redmine.get_status_id_by_name.return_value = 2

        engine._sync_board("b1")

        engine._redmine.update_ticket.assert_called_once()
        assert engine._redmine.update_ticket.call_args.args[0] == 42
        assert engine._redmine.update_ticket.call_args.kwargs.get("status_id") == 2

    def test_sync_board_handles_invalid_tickets(self):
        """Cards with invalid ticket IDs get warning comments."""
        engine = self._make_engine()

        board = self._board(
            [
                CardInfo(
                    id="c1",
                    name="[#9999] Ghost ticket",
                    list_id="l1",
                    list_name="Backlog",
                    ticket_id=9999,
                ),
            ],
            lists={"l1": "Backlog"},
        )
        engine._planka.fetch_board.return_value = board
        engine._redmine.fetch_ticket.return_value = None
        engine._planka.fetch_card_actions.return_value = []

        engine._sync_board("b1")

        engine._planka.create_comment.assert_called_once_with(
            "c1", "Warning: Redmine ticket #9999 was not found."
        )

    def test_sync_board_skips_unmanaged_cards(self):
        """Cards without [#ID] prefix are ignored."""
        engine = self._make_engine()

        board = self._board(
            [
                CardInfo(
                    id="c1",
                    name="No ticket prefix",
                    list_id="l1",
                    list_name="Backlog",
                ),
            ],
            lists={"l1": "Backlog"},
        )
        engine._planka.fetch_board.return_value = board

        engine._sync_board("b1")

        engine._redmine.fetch_ticket.assert_not_called()
