from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch


class TestFetchTicket:
    def _make_client(self):
        with patch("hermes.clients.redmine.Redmine") as mock_redmine_cls:
            from hermes.clients.redmine import RedmineClient

            client = RedmineClient("https://redmine.example.com", "key123", bot_user_id=99, users_file="/nonexistent")
            client._redmine = mock_redmine_cls.return_value
            return client

    def test_returns_ticket_info(self):
        client = self._make_client()

        issue = MagicMock()
        issue.id = 42
        issue.subject = "Fix login"
        issue.status.name = "New"
        del issue.assigned_to  # no assignee
        issue.custom_fields = []
        issue.journals = []
        client._redmine.issue.get.return_value = issue

        result = client.fetch_ticket(42, lookback_minutes=10)

        assert result is not None
        assert result.id == 42
        assert result.subject == "Fix login"
        assert result.status_name == "New"
        assert result.assignee_email is None

    def test_returns_none_for_not_found(self):
        client = self._make_client()

        from redminelib.exceptions import ResourceNotFoundError

        client._redmine.issue.get.side_effect = ResourceNotFoundError()

        result = client.fetch_ticket(9999, lookback_minutes=10)

        assert result is None

    def test_returns_none_for_other_exception(self):
        client = self._make_client()
        client._redmine.issue.get.side_effect = ConnectionError("timeout")

        result = client.fetch_ticket(42, lookback_minutes=10)

        assert result is None

    def test_resolves_assignee_email(self):
        client = self._make_client()

        issue = MagicMock()
        issue.id = 1
        issue.subject = "T"
        issue.status.name = "New"
        issue.assigned_to.id = 10
        issue.custom_fields = []
        issue.journals = []

        user = MagicMock()
        user.mail = "alice@example.com"
        client._redmine.user.get.return_value = user

        result = client.fetch_ticket(1, lookback_minutes=10)

        assert result.assignee_email == "alice@example.com"

    def test_caches_user_email_lookups(self):
        client = self._make_client()

        user = MagicMock()
        user.mail = "alice@example.com"
        client._redmine.user.get.return_value = user

        # Build two issues with same assignee
        for _ in range(2):
            issue = MagicMock()
            issue.id = 1
            issue.subject = "T"
            issue.status.name = "New"
            issue.assigned_to.id = 10
            issue.custom_fields = []
            issue.journals = []
            client._redmine.issue.get.return_value = issue
            client.fetch_ticket(1, lookback_minutes=10)

        # user.get should be called only once for user 10
        user_get_calls = [c for c in client._redmine.user.get.call_args_list if c.args == (10,)]
        assert len(user_get_calls) == 1


class TestFindLastHumanChange:
    def _make_client(self):
        with patch("hermes.clients.redmine.Redmine"):
            from hermes.clients.redmine import RedmineClient

            client = RedmineClient("https://redmine.example.com", "key123", bot_user_id=99, users_file="/nonexistent")
            return client

    def _make_journal(self, user_id, minutes_ago):
        j = MagicMock()
        j.user.id = user_id
        j.created_on = datetime.now(tz=UTC) - timedelta(minutes=minutes_ago)
        return j

    def test_finds_human_change(self):
        client = self._make_client()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        issue = MagicMock()
        issue.journals = [self._make_journal(user_id=1, minutes_ago=2)]

        result = client._find_last_human_change(issue, cutoff)

        assert result is not None

    def test_ignores_bot_changes(self):
        client = self._make_client()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        issue = MagicMock()
        issue.journals = [self._make_journal(user_id=99, minutes_ago=2)]

        result = client._find_last_human_change(issue, cutoff)

        assert result is None

    def test_ignores_changes_before_cutoff(self):
        client = self._make_client()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        issue = MagicMock()
        issue.journals = [self._make_journal(user_id=1, minutes_ago=30)]

        result = client._find_last_human_change(issue, cutoff)

        assert result is None

    def test_finds_most_recent_human_change(self):
        client = self._make_client()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        issue = MagicMock()
        issue.journals = [
            self._make_journal(user_id=1, minutes_ago=5),
            self._make_journal(user_id=1, minutes_ago=2),
        ]

        result = client._find_last_human_change(issue, cutoff)

        # Should return the more recent one (2 min ago)
        assert result is not None

    def test_handles_string_timestamp(self):
        client = self._make_client()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        j = MagicMock()
        j.user.id = 1
        j.created_on = (datetime.now(tz=UTC) - timedelta(minutes=2)).isoformat()

        issue = MagicMock()
        issue.journals = [j]

        result = client._find_last_human_change(issue, cutoff)

        assert result is not None

    def test_skips_journal_with_null_user(self):
        client = self._make_client()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        j = MagicMock()
        j.user = None
        j.created_on = datetime.now(tz=UTC) - timedelta(minutes=2)

        issue = MagicMock()
        issue.journals = [j]

        result = client._find_last_human_change(issue, cutoff)

        assert result is None

    def test_returns_none_for_empty_journals(self):
        client = self._make_client()
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=10)

        issue = MagicMock()
        issue.journals = []

        result = client._find_last_human_change(issue, cutoff)

        assert result is None


class TestGetTesterCustomFieldEmail:
    def _make_client(self):
        with patch("hermes.clients.redmine.Redmine"):
            from hermes.clients.redmine import RedmineClient

            client = RedmineClient("https://redmine.example.com", "key123", bot_user_id=99, users_file="/nonexistent")
            return client

    def test_extracts_tester_email(self):
        client = self._make_client()

        cf = MagicMock()
        cf.name = "Tester"
        cf.value = "10"

        issue = MagicMock()
        issue.custom_fields = [cf]

        user = MagicMock()
        user.mail = "tester@example.com"
        client._redmine.user.get.return_value = user

        result = client._get_user_custom_field_email(issue, "Tester")

        assert result == "tester@example.com"

    def test_returns_none_when_field_not_found(self):
        client = self._make_client()
        issue = MagicMock()
        issue.custom_fields = []

        result = client._get_user_custom_field_email(issue, "Tester")

        assert result is None

    def test_returns_none_when_field_value_empty(self):
        client = self._make_client()

        cf = MagicMock()
        cf.name = "Tester"
        cf.value = ""

        issue = MagicMock()
        issue.custom_fields = [cf]

        result = client._get_user_custom_field_email(issue, "Tester")

        assert result is None


class TestGetStatusIdByName:
    def _make_client(self):
        with patch("hermes.clients.redmine.Redmine"):
            from hermes.clients.redmine import RedmineClient

            client = RedmineClient("https://redmine.example.com", "key123", bot_user_id=99, users_file="/nonexistent")
            return client

    def test_finds_status_case_insensitive(self):
        client = self._make_client()

        s1 = MagicMock()
        s1.name = "In Progress"
        s1.id = 2
        client._redmine.issue_status.all.return_value = [s1]

        assert client.get_status_id_by_name("in progress") == 2
        assert client.get_status_id_by_name("In Progress") == 2

    def test_caches_statuses_after_first_call(self):
        client = self._make_client()

        s1 = MagicMock()
        s1.name = "New"
        s1.id = 1
        s2 = MagicMock()
        s2.name = "In Progress"
        s2.id = 2
        client._redmine.issue_status.all.return_value = [s1, s2]

        assert client.get_status_id_by_name("New") == 1
        assert client.get_status_id_by_name("in progress") == 2
        assert client.get_status_id_by_name("New") == 1

        # API should only be called once despite multiple lookups
        assert client._redmine.issue_status.all.call_count == 1

    def test_returns_none_when_not_found(self):
        client = self._make_client()
        client._redmine.issue_status.all.return_value = []

        assert client.get_status_id_by_name("Nonexistent") is None

    def test_prefix_match_for_planka_list_with_suffix(self):
        """'In progress (Today)' should match Redmine status 'In progress'."""
        client = self._make_client()

        s1 = MagicMock()
        s1.name = "In progress"
        s1.id = 3
        client._redmine.issue_status.all.return_value = [s1]

        assert client.get_status_id_by_name("In progress (Today)") == 3

    def test_prefix_match_prefers_longest_match(self):
        """When multiple statuses are prefixes, the longest one wins."""
        client = self._make_client()

        s1 = MagicMock()
        s1.name = "In"
        s1.id = 1
        s2 = MagicMock()
        s2.name = "In progress"
        s2.id = 3
        client._redmine.issue_status.all.return_value = [s1, s2]

        assert client.get_status_id_by_name("In progress (Today)") == 3
