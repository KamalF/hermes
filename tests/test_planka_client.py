from unittest.mock import MagicMock, patch

from hermes.clients.planka import PlankaClient


class TestFetchMyBoards:
    def _make_client(self):
        with patch("hermes.clients.planka.httpx.Client"):
            return PlankaClient("https://planka.example.com", "token123")

    def test_returns_boards_where_bot_is_member(self):
        client = self._make_client()
        client._http = MagicMock()
        client._http.get.return_value = MagicMock(
            json=lambda: {
                "included": {
                    "boardMemberships": [
                        {"boardId": "b1", "userId": "bot1"},
                        {"boardId": "b2", "userId": "human1"},
                        {"boardId": "b3", "userId": "bot1"},
                    ],
                    "boards": [
                        {"id": "b1"},
                        {"id": "b2"},
                        {"id": "b3"},
                    ],
                }
            },
            raise_for_status=lambda: None,
        )

        result = client.fetch_my_boards("bot1")

        assert set(result) == {"b1", "b3"}

    def test_returns_empty_when_no_memberships(self):
        client = self._make_client()
        client._http = MagicMock()
        client._http.get.return_value = MagicMock(
            json=lambda: {"included": {"boardMemberships": [], "boards": []}},
            raise_for_status=lambda: None,
        )

        result = client.fetch_my_boards("bot1")

        assert result == []

    def test_handles_string_vs_int_user_id(self):
        client = self._make_client()
        client._http = MagicMock()
        client._http.get.return_value = MagicMock(
            json=lambda: {
                "included": {
                    "boardMemberships": [{"boardId": "b1", "userId": 42}],
                    "boards": [{"id": "b1"}],
                }
            },
            raise_for_status=lambda: None,
        )

        result = client.fetch_my_boards("42")

        assert result == ["b1"]


class TestFetchBoard:
    def _make_client(self):
        with patch("hermes.clients.planka.httpx.Client"):
            return PlankaClient("https://planka.example.com", "token123")

    def test_parses_board_with_lists_cards_memberships(self):
        client = self._make_client()
        client._http = MagicMock()
        client._http.get.return_value = MagicMock(
            json=lambda: {
                "item": {"name": "Test Board"},
                "included": {
                    "lists": [
                        {"id": "l1", "name": "Backlog"},
                        {"id": "l2", "name": "Doing"},
                    ],
                    "cards": [
                        {"id": "c1", "name": "[#42] Fix bug", "listId": "l1"},
                        {"id": "c2", "name": "Unmanaged card", "listId": "l2"},
                    ],
                    "cardMemberships": [
                        {"cardId": "c1", "userId": "u1", "id": "m1"},
                    ],
                },
            },
            raise_for_status=lambda: None,
        )

        board = client.fetch_board("b1")

        assert board.name == "Test Board"
        assert board.lists == {"l1": "Backlog", "l2": "Doing"}
        assert len(board.cards) == 2

        card1 = next(c for c in board.cards if c.id == "c1")
        assert card1.ticket_id == 42
        assert card1.list_name == "Backlog"
        assert card1.membership_ids == {"u1": "m1"}

        card2 = next(c for c in board.cards if c.id == "c2")
        assert card2.ticket_id is None

    def test_handles_empty_board(self):
        client = self._make_client()
        client._http = MagicMock()
        client._http.get.return_value = MagicMock(
            json=lambda: {
                "item": {"name": "Empty Board"},
                "included": {"lists": [], "cards": [], "cardMemberships": []},
            },
            raise_for_status=lambda: None,
        )

        board = client.fetch_board("b1")

        assert board.cards == []
        assert board.lists == {}

    def test_handles_missing_included_keys(self):
        client = self._make_client()
        client._http = MagicMock()
        client._http.get.return_value = MagicMock(
            json=lambda: {"item": {"name": "Board"}, "included": {}},
            raise_for_status=lambda: None,
        )

        board = client.fetch_board("b1")

        assert board.cards == []
        assert board.lists == {}


class TestFetchCardActions:
    def _make_client(self):
        with patch("hermes.clients.planka.httpx.Client"):
            return PlankaClient("https://planka.example.com", "token123")

    def test_returns_action_items(self):
        client = self._make_client()
        client._http = MagicMock()
        actions = [{"type": "moveCard", "userId": "u1"}]
        client._http.get.return_value = MagicMock(
            json=lambda: {"items": actions},
            raise_for_status=lambda: None,
        )

        result = client.fetch_card_actions("c1")

        assert result == actions

    def test_returns_empty_when_no_items(self):
        client = self._make_client()
        client._http = MagicMock()
        client._http.get.return_value = MagicMock(
            json=lambda: {},
            raise_for_status=lambda: None,
        )

        result = client.fetch_card_actions("c1")

        assert result == []


