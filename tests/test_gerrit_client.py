from unittest.mock import MagicMock, patch

from hermes.clients.gerrit import (
    GerritClient,
    _aggregate_labels,
    _aggregate_reviewer_emails,
)
from hermes.models import GerritInfo


class TestExtractChangeNumber:
    def test_standard_url(self):
        assert GerritClient.extract_change_number("https://gerrit.example.com/c/proj/+/12345") == 12345

    def test_trailing_slash(self):
        assert GerritClient.extract_change_number("https://gerrit.example.com/c/proj/+/12345/") == 12345

    def test_patchset_suffix(self):
        assert GerritClient.extract_change_number("https://gerrit.example.com/c/proj/+/12345/3") == 12345

    def test_no_match_returns_none(self):
        assert GerritClient.extract_change_number("https://gerrit.example.com/c/proj") is None


class TestAggregateReviewerEmails:
    def test_voters_included(self):
        details = [
            {"labels": {"Code-Review": {"all": [{"email": "a@x.com", "value": 2}]}}, "messages": []}
        ]
        assert _aggregate_reviewer_emails(details) == ["a@x.com"]

    def test_zero_value_voters_excluded(self):
        details = [
            {"labels": {"Code-Review": {"all": [{"email": "a@x.com", "value": 0}]}}, "messages": []}
        ]
        assert _aggregate_reviewer_emails(details) == []

    def test_commenters_included(self):
        details = [{"labels": {}, "messages": [{"author": {"email": "b@x.com"}}]}]
        assert _aggregate_reviewer_emails(details) == ["b@x.com"]

    def test_deduplication(self):
        details = [
            {
                "labels": {"Code-Review": {"all": [{"email": "a@x.com", "value": 1}]}},
                "messages": [{"author": {"email": "a@x.com"}}],
            }
        ]
        result = _aggregate_reviewer_emails(details)
        assert result == ["a@x.com"]

    def test_none_email_filtered(self):
        details = [{"labels": {}, "messages": [{"author": {"email": None}}]}]
        assert _aggregate_reviewer_emails(details) == []

    def test_multiple_details_combined(self):
        details = [
            {"labels": {}, "messages": [{"author": {"email": "a@x.com"}}]},
            {"labels": {}, "messages": [{"author": {"email": "b@x.com"}}]},
        ]
        result = _aggregate_reviewer_emails(details)
        assert set(result) == {"a@x.com", "b@x.com"}


class TestAggregateLabels:
    def test_all_positive(self):
        details = [{"labels": {"Code-Review": {"all": [{"value": 2}]}}}]
        result = _aggregate_labels(details, ["Code-Review"])
        assert result == {"Code-Review": "+2"}

    def test_negative_formatted_without_plus(self):
        details = [{"labels": {"Code-Review": {"all": [{"value": -2}]}}}]
        result = _aggregate_labels(details, ["Code-Review"])
        assert result == {"Code-Review": "-2"}

    def test_mixed_takes_min(self):
        details = [
            {"labels": {"Code-Review": {"all": [{"value": 2}]}}},
            {"labels": {"Code-Review": {"all": [{"value": -1}]}}},
        ]
        result = _aggregate_labels(details, ["Code-Review"])
        assert result == {"Code-Review": "-1"}

    def test_absent_label_omitted(self):
        details = [{"labels": {}}]
        result = _aggregate_labels(details, ["Code-Review"])
        assert result == {}

    def test_zero_only_shows_pending(self):
        """Label present but no votes yet → shown as '?' (pending)."""
        details = [{"labels": {"Code-Review": {"all": [{"value": 0}]}}}]
        result = _aggregate_labels(details, ["Code-Review"])
        assert result == {"Code-Review": "?"}

    def test_some_voted_some_pending_appends_question_mark(self):
        """One change reviewed, another not yet → min value with '?' suffix."""
        details = [
            {"labels": {"Code-Review": {"all": [{"value": 1}]}}},
            {"labels": {"Code-Review": {"all": [{"value": 0}]}}},
        ]
        result = _aggregate_labels(details, ["Code-Review"])
        assert result == {"Code-Review": "+1?"}

    def test_multiple_labels_order_preserved(self):
        details = [
            {
                "labels": {
                    "Code-Review": {"all": [{"value": 2}]},
                    "Verified": {"all": [{"value": 1}]},
                }
            }
        ]
        result = _aggregate_labels(details, ["Code-Review", "Verified"])
        assert list(result.keys()) == ["Code-Review", "Verified"]
        assert result == {"Code-Review": "+2", "Verified": "+1"}


def _change(status="NEW", cr_value=0, email=None):
    """Helper to build a minimal Gerrit change dict."""
    entry = {"value": cr_value}
    if email:
        entry["email"] = email
    return {
        "status": status,
        "labels": {"Code-Review": {"all": [entry]}},
        "messages": [],
    }


class TestFetchGerritInfo:
    def _make_client(self):
        with patch("hermes.clients.gerrit.httpx.Client"):
            client = GerritClient("https://gerrit.example.com", "user", "pass")
        return client

    def test_invalid_url_returns_none(self):
        client = self._make_client()
        result = client.fetch_gerrit_info("https://gerrit.example.com/c/proj", 42, ["Code-Review"])
        assert result is None

    def test_single_open_change(self):
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(
            return_value=[_change(status="NEW", cr_value=2, email="a@x.com")]
        )

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, ["Code-Review"])

        assert result is not None
        assert result.open_count == 1
        assert result.total_count == 1
        assert result.search_url is None  # only one change → no search link
        assert result.labels == {"Code-Review": "+2"}
        assert "a@x.com" in result.reviewer_emails

    def test_multiple_changes_sets_search_url(self):
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(
            return_value=[
                _change(status="NEW", cr_value=2, email="a@x.com"),
                _change(status="NEW", cr_value=1, email="b@x.com"),
                _change(status="MERGED", cr_value=2, email="c@x.com"),
            ]
        )

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, ["Code-Review"])

        assert result is not None
        assert result.open_count == 2
        assert result.total_count == 3
        assert result.search_url == "https://gerrit.example.com/q/message:%22%2342%22"

    def test_abandoned_excluded_from_counts(self):
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(
            return_value=[
                _change(status="NEW"),
                _change(status="ABANDONED"),
            ]
        )

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, [])

        assert result.open_count == 1
        assert result.total_count == 1  # abandoned not counted

    def test_labels_from_open_only_not_merged(self):
        """Merged changes should not contribute to label aggregation."""
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(
            return_value=[
                _change(status="NEW", cr_value=1),    # open: contributes
                _change(status="MERGED", cr_value=-2), # merged: must NOT pull label down
            ]
        )

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, ["Code-Review"])

        assert result.labels == {"Code-Review": "+1"}

    def test_reviewer_emails_from_all_non_abandoned(self):
        """Voters/commenters from merged changes still count as reviewers."""
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(
            return_value=[
                _change(status="NEW", cr_value=1, email="open@x.com"),
                _change(status="MERGED", cr_value=2, email="merged@x.com"),
                _change(status="ABANDONED", cr_value=1, email="abandoned@x.com"),
            ]
        )

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, ["Code-Review"])

        assert "open@x.com" in result.reviewer_emails
        assert "merged@x.com" in result.reviewer_emails
        assert "abandoned@x.com" not in result.reviewer_emails

    def test_search_empty_falls_back_to_primary(self):
        """When search returns nothing, fall back to fetching the change from the URL."""
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(return_value=[])
        primary = _change(status="NEW", cr_value=2, email="a@x.com")
        client.get_change_detail = MagicMock(return_value=primary)

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, ["Code-Review"])

        assert result is not None
        assert result.open_count == 1
        assert result.total_count == 1
        assert result.search_url is None
        assert result.labels == {"Code-Review": "+2"}

    def test_search_exception_falls_back_to_primary(self):
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(side_effect=Exception("timeout"))
        primary = _change(status="NEW", cr_value=2, email="a@x.com")
        client.get_change_detail = MagicMock(return_value=primary)

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, ["Code-Review"])

        assert result is not None
        assert result.labels == {"Code-Review": "+2"}

    def test_search_empty_and_fallback_fails_returns_empty_info(self):
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(return_value=[])
        client.get_change_detail = MagicMock(side_effect=Exception("not found"))

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, ["Code-Review"])

        assert isinstance(result, GerritInfo)
        assert result.reviewer_emails == []
        assert result.labels == {}

    def test_returns_gerrit_info_type(self):
        client = self._make_client()
        client.search_changes_for_ticket = MagicMock(return_value=[_change(status="NEW")])

        result = client.fetch_gerrit_info("https://gerrit/c/proj/+/12345", 42, [])

        assert isinstance(result, GerritInfo)
