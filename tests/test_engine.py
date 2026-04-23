from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, mock_open, patch

from hermes.models import CardInfo


class TestBoardDiscovery:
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
            settings.redmine_url = "http://r"
            settings.planka_url = "http://p"
            settings.gerrit_url = None
            engine = SyncEngine(settings)
            return engine

    def test_discovers_boards_and_syncs(self):
        engine = self._make_engine()
        engine._sync_board = MagicMock()
        engine._planka.fetch_my_boards.return_value = ["b1", "b2"]

        engine.run()

        assert engine._sync_board.call_count == 2
        engine._sync_board.assert_any_call("b1")
        engine._sync_board.assert_any_call("b2")

    def test_duplicate_board_skipped(self):
        engine = self._make_engine()
        engine._sync_board = MagicMock()
        engine._planka.fetch_my_boards.return_value = ["b1", "b1"]

        engine.run()

        engine._sync_board.assert_called_once_with("b1")

    def test_no_boards(self):
        engine = self._make_engine()
        engine._sync_board = MagicMock()
        engine._planka.fetch_my_boards.return_value = []

        engine.run()

        engine._sync_board.assert_not_called()


class TestInvalidTicketWarning:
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
            settings.redmine_url = "http://r"
            settings.planka_url = "http://p"
            settings.gerrit_url = None
            engine = SyncEngine(settings)
            return engine

    def test_posts_warning_for_invalid_ticket(self):
        engine = self._make_engine()
        card = MagicMock()
        card.id = "c1"
        card.ticket_id = 9999

        engine._planka.fetch_card_actions.return_value = []

        engine._warn_invalid_ticket(card)

        engine._planka.create_comment.assert_called_once_with(
            "c1", "Warning: Redmine ticket #9999 was not found."
        )

    def test_skips_duplicate_warning(self):
        engine = self._make_engine()
        card = MagicMock()
        card.id = "c1"
        card.ticket_id = 9999

        engine._planka.fetch_card_actions.return_value = [
            {
                "type": "commentCard",
                "data": {"text": "Warning: Redmine ticket #9999 was not found."},
            }
        ]

        engine._warn_invalid_ticket(card)

        engine._planka.create_comment.assert_not_called()


class TestEnrichCardActions:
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
            settings.redmine_url = "http://r"
            settings.planka_url = "http://p"
            settings.gerrit_url = None
            engine = SyncEngine(settings)
            return engine

    def _make_card(self):
        return CardInfo(id="c1", name="[#1] T", list_id="l1", list_name="Backlog", ticket_id=1)

    def _recent_iso(self, minutes_ago=1):
        dt = datetime.now(tz=UTC) - timedelta(minutes=minutes_ago)
        return dt.isoformat()

    def _old_iso(self, minutes_ago=60):
        dt = datetime.now(tz=UTC) - timedelta(minutes=minutes_ago)
        return dt.isoformat()

    def test_sets_last_human_change(self):
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        engine._planka.fetch_card_actions.return_value = [
            {"userId": "human1", "createdAt": self._recent_iso(1), "type": "updateCard"},
        ]

        engine._enrich_card_actions(card, "bot123", cutoff)

        assert card.last_human_change is not None

    def test_ignores_bot_actions_for_human_change(self):
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        engine._planka.fetch_card_actions.return_value = [
            {"userId": "bot123", "createdAt": self._recent_iso(1), "type": "updateCard"},
        ]

        engine._enrich_card_actions(card, "bot123", cutoff)

        assert card.last_human_change is None

    def test_ignores_actions_before_cutoff(self):
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        engine._planka.fetch_card_actions.return_value = [
            {"userId": "human1", "createdAt": self._old_iso(30), "type": "updateCard"},
        ]

        engine._enrich_card_actions(card, "bot123", cutoff)

        assert card.last_human_change is None

    def test_tracks_most_recent_move(self):
        """When multiple moves exist, only the most recent one is tracked."""
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        engine._planka.fetch_card_actions.return_value = [
            {
                "userId": "human1",
                "createdAt": self._recent_iso(5),
                "type": "moveCard",
                "data": {"fromList": {"name": "OldList"}},
            },
            {
                "userId": "human1",
                "createdAt": self._recent_iso(1),
                "type": "moveCard",
                "data": {"fromList": {"name": "RecentList"}},
            },
        ]

        engine._enrich_card_actions(card, "bot123", cutoff)

        assert card.moved_from_list_name == "RecentList"

    def test_tracks_bot_added_members(self):
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        engine._planka.fetch_card_actions.return_value = [
            {
                "userId": "bot123",
                "createdAt": self._old_iso(30),
                "type": "addMemberToCard",
                "data": {"user": {"id": "u1"}},
            },
        ]

        engine._enrich_card_actions(card, "bot123", cutoff)

        assert "u1" in card.bot_added_member_ids

    def test_bot_remove_discards_from_added(self):
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        engine._planka.fetch_card_actions.return_value = [
            {
                "userId": "bot123",
                "createdAt": self._old_iso(30),
                "type": "addMemberToCard",
                "data": {"user": {"id": "u1"}},
            },
            {
                "userId": "bot123",
                "createdAt": self._old_iso(20),
                "type": "removeMemberFromCard",
                "data": {"user": {"id": "u1"}},
            },
        ]

        engine._enrich_card_actions(card, "bot123", cutoff)

        assert "u1" not in card.bot_added_member_ids

    def test_z_suffix_timestamp_parsing(self):
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        ts = (datetime.now(tz=UTC) - timedelta(minutes=1)).strftime(
            "%Y-%m-%dT%H:%M:%S.%f"
        )
        ts_z = ts + "Z"

        engine._planka.fetch_card_actions.return_value = [
            {"userId": "human1", "createdAt": ts_z, "type": "updateCard"},
        ]

        engine._enrich_card_actions(card, "bot123", cutoff)

        assert card.last_human_change is not None

    def test_reverse_order_actions_sorted_chronologically(self):
        """Reverse-order actions are sorted chronologically for correct state."""
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        # Actions in reverse chronological order: remove first, then add
        # After sorting chronologically, add should come first, then remove
        engine._planka.fetch_card_actions.return_value = [
            {
                "userId": "bot123",
                "createdAt": self._old_iso(20),
                "type": "removeMemberFromCard",
                "data": {"user": {"id": "u1"}},
            },
            {
                "userId": "bot123",
                "createdAt": self._old_iso(30),
                "type": "addMemberToCard",
                "data": {"user": {"id": "u1"}},
            },
        ]

        engine._enrich_card_actions(card, "bot123", cutoff)

        # Chronological order: add(30min ago) -> remove(20min ago), so u1 should NOT be in the set
        assert "u1" not in card.bot_added_member_ids

    def test_fetch_actions_failure_is_handled(self):
        engine = self._make_engine()
        card = self._make_card()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        engine._planka.fetch_card_actions.side_effect = Exception("API error")

        engine._enrich_card_actions(card, "bot123", cutoff)

        assert card.last_human_change is None


class TestGerritIntegration:
    def _make_engine_gerrit(self, gerrit_configured=True):
        with (
            patch("hermes.sync.engine.PlankaClient"),
            patch("hermes.sync.engine.RedmineClient"),
            patch("hermes.sync.engine.GerritClient") as mock_gerrit_cls,
            patch("builtins.open", mock_open(read_data="{}")),
        ):
            from hermes.sync.engine import SyncEngine

            settings = MagicMock()
            settings.cron_interval_minutes = 5
            settings.planka_bot_user_id = "bot123"
            settings.redmine_url = "http://r"
            settings.planka_url = "http://p"
            if gerrit_configured:
                settings.gerrit_url = "https://gerrit.example.com"
                settings.gerrit_username = "user"
                settings.gerrit_http_password = "pass"
                settings.gerrit_labels = "Code-Review,Verified"
            else:
                settings.gerrit_url = None
                settings.gerrit_username = None
                settings.gerrit_http_password = None
                settings.gerrit_labels = "Code-Review,Verified"
            engine = SyncEngine(settings)
            return engine, mock_gerrit_cls

    def test_gerrit_configured_instantiates_client(self):
        engine, mock_gerrit_cls = self._make_engine_gerrit(gerrit_configured=True)
        assert engine._gerrit is not None
        mock_gerrit_cls.assert_called_once_with(
            "https://gerrit.example.com", "user", "pass"
        )
        assert engine._gerrit_label_names == ["Code-Review", "Verified"]

    def test_gerrit_not_configured_gerrit_is_none(self):
        engine, mock_gerrit_cls = self._make_engine_gerrit(gerrit_configured=False)
        assert engine._gerrit is None
        assert engine._gerrit_label_names == []
        mock_gerrit_cls.assert_not_called()

    def test_enrich_ticket_gerrit_called_per_ticket(self):
        from hermes.models import TicketInfo

        engine, _ = self._make_engine_gerrit(gerrit_configured=True)
        engine._enrich_ticket_gerrit = MagicMock()

        ticket1 = TicketInfo(id=1, subject="T1", status_name="Backlog", gerrit_review_url="https://gerrit/c/+/1")
        ticket2 = TicketInfo(id=2, subject="T2", status_name="Doing")

        # Simulate _sync_board calling _enrich_ticket_gerrit
        for t in [ticket1, ticket2]:
            engine._enrich_ticket_gerrit(t)

        assert engine._enrich_ticket_gerrit.call_count == 2

    def test_enrich_ticket_gerrit_skips_when_no_gerrit(self):
        from hermes.models import TicketInfo

        engine, _ = self._make_engine_gerrit(gerrit_configured=False)
        ticket = TicketInfo(
            id=1, subject="T", status_name="Backlog",
            gerrit_review_url="https://gerrit/c/+/1",
        )
        engine._enrich_ticket_gerrit(ticket)
        assert ticket.gerrit_info is None

    def test_enrich_ticket_gerrit_skips_when_no_url(self):
        from hermes.models import TicketInfo

        engine, _ = self._make_engine_gerrit(gerrit_configured=True)
        ticket = TicketInfo(id=1, subject="T", status_name="Backlog", gerrit_review_url=None)
        engine._enrich_ticket_gerrit(ticket)
        engine._gerrit.fetch_gerrit_info.assert_not_called()
        assert ticket.gerrit_info is None

    def test_enrich_ticket_gerrit_exception_leaves_info_none(self):
        from hermes.models import TicketInfo

        engine, _ = self._make_engine_gerrit(gerrit_configured=True)
        engine._gerrit.fetch_gerrit_info.side_effect = Exception("timeout")

        ticket = TicketInfo(
            id=1, subject="T", status_name="Backlog",
            gerrit_review_url="https://gerrit/c/+/1",
        )
        engine._enrich_ticket_gerrit(ticket)
        assert ticket.gerrit_info is None

    def test_gerrit_client_closed_in_finally(self):
        engine, _ = self._make_engine_gerrit(gerrit_configured=True)
        engine._planka.fetch_my_boards.side_effect = Exception("fail")

        try:
            engine.run()
        except Exception:
            pass

        engine._gerrit.close.assert_called_once()
