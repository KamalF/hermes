import time
from unittest.mock import MagicMock

from hermes.models import CardInfo, ChangeOrigin, GerritInfo, TicketInfo
from hermes.sync.reconciler import (
    _determine_origin,
    _resolve_list_id,
    _sync_gerrit_reviewers,
    _upsert_description,
    reconcile_pair,
)

REDMINE_URL = "http://r"
PLANKA_URL = "http://p"


def _lists():
    return {"l1": "Backlog", "l2": "Doing", "l3": "Done"}


def _planka_users():
    return {"alice@example.com": "u1", "bob@example.com": "u2"}


def _desc(ticket_id: int) -> str:
    """Pre-built description that the sync considers already up-to-date."""
    return f"[#{ticket_id}]({REDMINE_URL}/issues/{ticket_id})"


def _reconcile(ticket, card, lists=None, planka_users=None, planka=None, redmine=None):
    """Thin wrapper that fills in required keyword args."""
    return reconcile_pair(
        ticket,
        card,
        lists if lists is not None else _lists(),
        planka_users if planka_users is not None else _planka_users(),
        planka or MagicMock(),
        redmine or MagicMock(),
        redmine_url=REDMINE_URL,
        planka_url=PLANKA_URL,
        user_display_names={},
    )


class TestDetermineOrigin:
    def test_redmine_human_only(self):
        ticket = TicketInfo(id=1, subject="T", status_name="New", last_human_change=100.0)
        card = CardInfo(id="c1", name="[#1] T", list_id="l1", list_name="Backlog")
        assert _determine_origin(ticket, card) == (ChangeOrigin.HUMAN, ChangeOrigin.BOT)

    def test_planka_human_only(self):
        ticket = TicketInfo(id=1, subject="T", status_name="New")
        card = CardInfo(
            id="c1", name="[#1] T", list_id="l1", list_name="Backlog", last_human_change=100.0
        )
        assert _determine_origin(ticket, card) == (ChangeOrigin.BOT, ChangeOrigin.HUMAN)

    def test_both_bot(self):
        ticket = TicketInfo(id=1, subject="T", status_name="New")
        card = CardInfo(id="c1", name="[#1] T", list_id="l1", list_name="Backlog")
        assert _determine_origin(ticket, card) == (ChangeOrigin.BOT, ChangeOrigin.BOT)

    def test_both_human_redmine_newer(self):
        ticket = TicketInfo(id=1, subject="T", status_name="New", last_human_change=200.0)
        card = CardInfo(
            id="c1", name="[#1] T", list_id="l1", list_name="Backlog", last_human_change=100.0
        )
        assert _determine_origin(ticket, card) == (ChangeOrigin.HUMAN, ChangeOrigin.BOT)

    def test_both_human_planka_newer(self):
        ticket = TicketInfo(id=1, subject="T", status_name="New", last_human_change=100.0)
        card = CardInfo(
            id="c1", name="[#1] T", list_id="l1", list_name="Backlog", last_human_change=200.0
        )
        assert _determine_origin(ticket, card) == (ChangeOrigin.BOT, ChangeOrigin.HUMAN)


class TestResolveListId:
    def test_exact_match(self):
        assert _resolve_list_id("Backlog", _lists()) == "l1"
        assert _resolve_list_id("Doing", _lists()) == "l2"

    def test_case_insensitive_match(self):
        assert _resolve_list_id("backlog", _lists()) == "l1"
        assert _resolve_list_id("DOING", _lists()) == "l2"
        assert _resolve_list_id("done", _lists()) == "l3"

    def test_prefix_match(self):
        lists = {"l1": "Backlog — Dev", "l2": "Doing"}
        assert _resolve_list_id("Backlog", lists) == "l1"

    def test_no_match(self):
        assert _resolve_list_id("Nonexistent", _lists()) is None


class TestReconcilePair:
    def _card(self, **kwargs):
        defaults = dict(
            id="c1",
            name="[#1] T",
            list_id="l1",
            list_name="Backlog",
            ticket_id=1,
            description=_desc(1),
        )
        defaults.update(kwargs)
        return CardInfo(**defaults)

    def _ticket(self, **kwargs):
        defaults = dict(id=1, subject="T", status_name="Backlog")
        defaults.update(kwargs)
        return TicketInfo(**defaults)

    def test_case1_redmine_human_updates_planka(self):
        planka = MagicMock()
        ticket = self._ticket(
            subject="Updated title",
            status_name="Doing",
            assignee_email="alice@example.com",
            last_human_change=time.time(),
        )
        card = self._card(name="[#1] Old title")

        _reconcile(ticket, card, planka=planka)

        planka.update_card.assert_called_once_with("c1", listId="l2", name="[#1] Updated title")
        planka.add_card_membership.assert_called_once_with("c1", "u1")
        planka.remove_card_membership.assert_not_called()

    def test_case1_preserves_human_added_members(self):
        planka = MagicMock()
        ticket = self._ticket(
            assignee_email="alice@example.com",
            last_human_change=time.time(),
        )
        card = self._card(membership_ids={"u2": "m2", "u3": "m3"})  # u3 is human-added

        _reconcile(ticket, card, planka=planka)

        planka.add_card_membership.assert_called_once_with("c1", "u1")
        planka.remove_card_membership.assert_not_called()

    def test_case1_removes_bot_added_members_no_longer_in_roles(self):
        planka = MagicMock()
        ticket = self._ticket(
            assignee_email="alice@example.com",
            last_human_change=time.time(),
        )
        card = self._card(
            membership_ids={"u1": "m1", "u2": "m2"},
            bot_added_member_ids={"u1", "u2"},
        )

        _reconcile(ticket, card, planka=planka)

        # u1 is assignee → kept, u2 is bot-added and not in roles → removed
        planka.add_card_membership.assert_not_called()
        planka.remove_card_membership.assert_called_once_with("c1", "u2")

    def test_case1_adds_and_removes_simultaneously(self):
        planka = MagicMock()
        ticket = self._ticket(
            assignee_email="bob@example.com",
            last_human_change=time.time(),
        )
        card = self._card(
            membership_ids={"u1": "m1"},
            bot_added_member_ids={"u1"},
        )

        _reconcile(ticket, card, planka=planka)

        planka.add_card_membership.assert_called_once_with("c1", "u2")
        planka.remove_card_membership.assert_called_once_with("c1", "u1")

    def test_case1_no_roles_removes_only_bot_added(self):
        planka = MagicMock()
        ticket = self._ticket(last_human_change=time.time())
        card = self._card(
            membership_ids={"u1": "m1", "u3": "m3"},
            bot_added_member_ids={"u1"},
        )

        _reconcile(ticket, card, planka=planka)

        planka.add_card_membership.assert_not_called()
        planka.remove_card_membership.assert_called_once_with("c1", "u1")

    def test_case1_adds_tester_as_member(self):
        planka = MagicMock()
        ticket = self._ticket(
            assignee_email="alice@example.com",
            tester_email="bob@example.com",
            last_human_change=time.time(),
        )
        card = self._card()

        _reconcile(ticket, card, planka=planka)

        assert planka.add_card_membership.call_count == 2
        planka.add_card_membership.assert_any_call("c1", "u1")
        planka.add_card_membership.assert_any_call("c1", "u2")

    def test_case2_planka_human_updates_redmine(self):
        """Case 2: card moved from matching list → write status to Redmine."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.side_effect = [2, 1]  # destination=2, current=1

        ticket = self._ticket(status_name="Backlog")
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_called_once()
        assert redmine.update_ticket.call_args.args[0] == 1
        assert redmine.update_ticket.call_args.kwargs.get("status_id") == 2

    def test_case2_case_insensitive_from_list(self):
        """Case 2: from-list matching is case-insensitive."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.side_effect = [2, 1]  # destination=2, current=1

        ticket = self._ticket(status_name="Backlog")
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="backlog",  # lowercase
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_called_once()
        assert redmine.update_ticket.call_args.kwargs.get("status_id") == 2

    def test_case2_assignee_removed_from_card_clears_redmine(self):
        """Case 2: assignee resolvable but not on card → cleared on Redmine."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.return_value = 2

        ticket = self._ticket(
            status_name="Backlog",
            assignee_email="alice@example.com",
        )
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
            membership_ids={},
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_called_once()
        kwargs = redmine.update_ticket.call_args.kwargs
        assert "assignee_id" in kwargs
        assert kwargs["assignee_id"] is None

    def test_case2_tester_removed_from_card_clears_redmine(self):
        """Case 2: tester resolvable but not on card → cleared on Redmine."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.return_value = 2

        ticket = self._ticket(
            status_name="Backlog",
            tester_email="bob@example.com",
        )
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
            membership_ids={},
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_called_once()
        kwargs = redmine.update_ticket.call_args.kwargs
        assert "tester_user_id" in kwargs
        assert kwargs["tester_user_id"] is None

    def test_case2_one_member_remaining_becomes_assignee(self):
        """Case 2: 1 person remaining (not tester) → becomes assignee."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.return_value = 2
        redmine.get_user_id_by_email.return_value = 42

        ticket = self._ticket(status_name="Backlog")
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
            membership_ids={"u1": "m1"},
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_called_once()
        assert redmine.update_ticket.call_args.kwargs.get("assignee_id") == 42

    def test_case2_no_redmine_roles_one_member_becomes_assignee(self):
        """Case 2: No Redmine assignee/tester, 1 card member → becomes assignee."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.return_value = 2
        redmine.get_user_id_by_email.return_value = 99

        ticket = self._ticket(status_name="Backlog")
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
            membership_ids={"u2": "m2"},
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_called_once()
        assert redmine.update_ticket.call_args.kwargs.get("assignee_id") == 99

    def test_case2_one_member_is_tester_no_assignee_reassignment(self):
        """Case 2: 1 person remaining IS the tester → no assignee reassignment."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.side_effect = [2, 1]  # destination=2, current=1

        ticket = self._ticket(
            status_name="Backlog",
            tester_email="alice@example.com",
        )
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
            membership_ids={"u1": "m1"},  # u1 = alice = tester
        )

        _reconcile(ticket, card, redmine=redmine)

        assert "assignee_id" not in redmine.update_ticket.call_args.kwargs

    def test_case2_assignee_not_resolvable_no_role_update(self):
        """Case 2: assignee email not resolvable on board → no assignee change."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.side_effect = [2, 1]  # destination=2, current=1

        ticket = self._ticket(
            status_name="Backlog",
            assignee_email="unknown@example.com",
        )
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
            membership_ids={},
        )

        _reconcile(ticket, card, redmine=redmine)

        assert "assignee_id" not in redmine.update_ticket.call_args.kwargs

    def test_case2_leaves_as_is_when_no_matching_status(self):
        """Case 2: card moved to list with no matching Redmine status → leave as-is."""
        planka = MagicMock()
        redmine = MagicMock()
        redmine.get_status_id_by_name.return_value = None

        ticket = self._ticket(status_name="Backlog")
        card = self._card(
            list_id="l99",
            list_name="Nonexistent",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
        )

        _reconcile(ticket, card, planka=planka, redmine=redmine)

        planka.update_card.assert_not_called()
        redmine.update_ticket.assert_not_called()

    def test_case2_no_update_when_status_already_matches(self):
        """Case 2: card moved back to list matching current Redmine status → no Redmine call."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.return_value = 2  # same for both current and destination

        ticket = self._ticket(status_name="Doing")
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",  # was moved away and back
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_not_called()

    def test_case2_updates_even_when_moved_from_mismatch(self):
        """Case 2: card moved from a non-matching list to a valid status list → still update."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.side_effect = [3, 1]  # destination=3, current=1

        ticket = self._ticket(status_name="Backlog")
        card = self._card(
            list_id="l3",
            list_name="Done",
            last_human_change=time.time(),
            moved_from_list_name="Doing",  # doesn't match "Backlog", but destination is valid
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_called_once()
        assert redmine.update_ticket.call_args.kwargs.get("status_id") == 3

    def test_case2_no_update_when_assignee_already_set(self):
        """Case 2: sole card member is already the Redmine assignee → no member update."""
        redmine = MagicMock()
        redmine.get_status_id_by_name.return_value = None  # non-status destination

        ticket = self._ticket(
            status_name="Backlog",
            assignee_email="alice@example.com",
        )
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            moved_from_list_name="Backlog",
            membership_ids={"u1": "m1"},  # u1 = alice, already the assignee
        )

        _reconcile(ticket, card, redmine=redmine)

        redmine.update_ticket.assert_not_called()

    def test_case2_leaves_as_is_when_no_move_tracked(self):
        """Case 2: no moved_from at all (membership-only change) → no status write."""
        planka = MagicMock()
        redmine = MagicMock()

        ticket = self._ticket(status_name="Backlog")
        card = self._card(
            list_id="l2",
            list_name="Doing",
            last_human_change=time.time(),
            # moved_from_list_name is None
        )

        _reconcile(ticket, card, planka=planka, redmine=redmine)

        planka.update_card.assert_not_called()
        redmine.update_ticket.assert_not_called()

    def test_case3_both_bot_noop(self):
        """Case 3: both sides bot → no-op."""
        planka = MagicMock()
        redmine = MagicMock()

        ticket = self._ticket()
        card = self._card()

        _reconcile(ticket, card, planka=planka, redmine=redmine)

        planka.update_card.assert_not_called()
        redmine.update_ticket.assert_not_called()


class TestDescriptionSync:
    """Description is always synced (before case determination)."""

    def test_adds_ticket_link_to_empty_description(self):
        planka = MagicMock()
        ticket = TicketInfo(id=1, subject="T", status_name="Backlog")
        card = CardInfo(
            id="c1", name="[#1] T", list_id="l1", list_name="Backlog",
            ticket_id=1, description="",
        )

        reconcile_pair(
            ticket, card, {"l1": "Backlog"}, {}, planka, MagicMock(),
            redmine_url=REDMINE_URL, planka_url=PLANKA_URL, user_display_names={},
        )

        planka.update_card.assert_called_once_with(
            "c1", description=f"[#1]({REDMINE_URL}/issues/1)"
        )

    def test_no_update_when_description_already_correct(self):
        planka = MagicMock()
        ticket = TicketInfo(id=1, subject="T", status_name="Backlog")
        card = CardInfo(
            id="c1", name="[#1] T", list_id="l1", list_name="Backlog",
            ticket_id=1, description=f"[#1]({REDMINE_URL}/issues/1)",
        )

        reconcile_pair(
            ticket, card, {"l1": "Backlog"}, {}, planka, MagicMock(),
            redmine_url=REDMINE_URL, planka_url=PLANKA_URL, user_display_names={},
        )

        planka.update_card.assert_not_called()

    def test_adds_gerrit_link_below_ticket_link(self):
        planka = MagicMock()
        ticket = TicketInfo(
            id=1, subject="T", status_name="Backlog",
            gerrit_review_url="https://gerrit.example.com/c/123",
        )
        card = CardInfo(
            id="c1", name="[#1] T", list_id="l1", list_name="Backlog",
            ticket_id=1, description="",
        )

        reconcile_pair(
            ticket, card, {"l1": "Backlog"}, {}, planka, MagicMock(),
            redmine_url=REDMINE_URL, planka_url=PLANKA_URL, user_display_names={},
        )

        desc = planka.update_card.call_args.kwargs["description"]
        lines = desc.split("\n")
        assert lines[0] == f"[#1]({REDMINE_URL}/issues/1)"
        assert lines[1] == "[Gerrit Review](https://gerrit.example.com/c/123)"

    def test_removes_gerrit_link_when_field_cleared(self):
        planka = MagicMock()
        ticket = TicketInfo(id=1, subject="T", status_name="Backlog", gerrit_review_url=None)
        existing_desc = (
            f"[#1]({REDMINE_URL}/issues/1)\n"
            "[Gerrit Review](https://gerrit.example.com/c/123)"
        )
        card = CardInfo(
            id="c1", name="[#1] T", list_id="l1", list_name="Backlog",
            ticket_id=1, description=existing_desc,
        )

        reconcile_pair(
            ticket, card, {"l1": "Backlog"}, {}, planka, MagicMock(),
            redmine_url=REDMINE_URL, planka_url=PLANKA_URL, user_display_names={},
        )

        desc = planka.update_card.call_args.kwargs["description"]
        assert "Gerrit Review" not in desc


class TestUpsertDescriptionGerritLabels:
    REDMINE_URL = "http://r"
    GERRIT_URL = "https://gerrit.example.com/c/proj/+/12345"

    def _base_desc(self, ticket_id=1):
        return (
            f"[#{ticket_id}]({self.REDMINE_URL}/issues/{ticket_id})\n"
            f"[Gerrit Review]({self.GERRIT_URL})"
        )

    def test_labels_inserted_after_gerrit_link(self):
        gerrit_info = GerritInfo(reviewer_emails=[], labels={"Code-Review": "+2"})
        result = _upsert_description(
            self._base_desc(),
            1,
            self.REDMINE_URL,
            self.GERRIT_URL,
            gerrit_info=gerrit_info,
            gerrit_label_names=["Code-Review"],
        )
        lines = result.split("\n")
        assert lines[0].startswith("[#1]")
        assert lines[1].startswith("[Gerrit Review]")
        assert lines[2] == "**Gerrit Labels**"
        assert lines[3] == "Code-Review: +2"

    def test_labels_updated_when_already_present(self):
        existing = (
            f"[#1]({self.REDMINE_URL}/issues/1)\n"
            f"[Gerrit Review]({self.GERRIT_URL})\n"
            "**Gerrit Labels**\n"
            "Code-Review: +1"
        )
        gerrit_info = GerritInfo(reviewer_emails=[], labels={"Code-Review": "+2"})
        result = _upsert_description(
            existing,
            1,
            self.REDMINE_URL,
            self.GERRIT_URL,
            gerrit_info=gerrit_info,
            gerrit_label_names=["Code-Review"],
        )
        lines = result.split("\n")
        assert lines[2] == "**Gerrit Labels**"
        assert lines[3] == "Code-Review: +2"
        # No duplicate header
        assert sum(1 for l in lines if l == "**Gerrit Labels**") == 1

    def test_labels_removed_when_empty(self):
        existing = (
            f"[#1]({self.REDMINE_URL}/issues/1)\n"
            f"[Gerrit Review]({self.GERRIT_URL})\n"
            "**Gerrit Labels**\n"
            "Code-Review: +1"
        )
        gerrit_info = GerritInfo(reviewer_emails=[], labels={})
        result = _upsert_description(
            existing,
            1,
            self.REDMINE_URL,
            self.GERRIT_URL,
            gerrit_info=gerrit_info,
        )
        assert "**Gerrit Labels**" not in result
        assert "Code-Review" not in result

    def test_labels_removed_when_gerrit_info_none(self):
        existing = (
            f"[#1]({self.REDMINE_URL}/issues/1)\n"
            f"[Gerrit Review]({self.GERRIT_URL})\n"
            "**Gerrit Labels**\n"
            "Code-Review: +1"
        )
        result = _upsert_description(
            existing,
            1,
            self.REDMINE_URL,
            self.GERRIT_URL,
            gerrit_info=None,
        )
        assert "**Gerrit Labels**" not in result

    def test_labels_inserted_after_ticket_when_no_gerrit_link(self):
        base = f"[#1]({self.REDMINE_URL}/issues/1)"
        gerrit_info = GerritInfo(reviewer_emails=[], labels={"Code-Review": "+2"})
        result = _upsert_description(
            base,
            1,
            self.REDMINE_URL,
            None,  # no gerrit URL
            gerrit_info=gerrit_info,
            gerrit_label_names=["Code-Review"],
        )
        lines = result.split("\n")
        assert lines[0].startswith("[#1]")
        assert lines[1] == "**Gerrit Labels**"
        assert lines[2] == "Code-Review: +2"

    def test_label_order_follows_gerrit_label_names(self):
        gerrit_info = GerritInfo(
            reviewer_emails=[],
            labels={"Code-Review": "+2", "Verified": "+1"},
        )
        result = _upsert_description(
            self._base_desc(),
            1,
            self.REDMINE_URL,
            self.GERRIT_URL,
            gerrit_info=gerrit_info,
            gerrit_label_names=["Verified", "Code-Review"],
        )
        lines = result.split("\n")
        # Values line should follow gerrit_label_names order
        assert lines[3] == "Verified: +1  Code-Review: +2"

    def test_multiple_labels_double_space_separated(self):
        gerrit_info = GerritInfo(
            reviewer_emails=[],
            labels={"Code-Review": "+2", "Verified": "+1"},
        )
        result = _upsert_description(
            self._base_desc(),
            1,
            self.REDMINE_URL,
            self.GERRIT_URL,
            gerrit_info=gerrit_info,
            gerrit_label_names=["Code-Review", "Verified"],
        )
        lines = result.split("\n")
        assert lines[3] == "Code-Review: +2  Verified: +1"

    def test_single_change_shows_review_link(self):
        """total_count == 1 → no search_url → [Gerrit Review] line kept."""
        gerrit_info = GerritInfo(
            reviewer_emails=[], labels={},
            open_count=1, total_count=1, search_url=None,
        )
        result = _upsert_description(
            self._base_desc(),
            1,
            self.REDMINE_URL,
            self.GERRIT_URL,
            gerrit_info=gerrit_info,
        )
        lines = result.split("\n")
        assert lines[1] == f"[Gerrit Review]({self.GERRIT_URL})"

    def test_multiple_changes_shows_search_link_with_counts(self):
        """total_count > 1 → search_url set → [Gerrit Search] line with counts."""
        search_url = "https://gerrit.example.com/q/message:%22%2342%22"
        gerrit_info = GerritInfo(
            reviewer_emails=[], labels={},
            open_count=2, total_count=3, search_url=search_url,
        )
        result = _upsert_description(
            self._base_desc(),
            1,
            self.REDMINE_URL,
            self.GERRIT_URL,
            gerrit_info=gerrit_info,
        )
        lines = result.split("\n")
        assert lines[1] == f"[Gerrit Search]({search_url}) \u2014 2 open / 3 total"

    def test_existing_review_link_replaced_by_search_link(self):
        """An existing [Gerrit Review] line is overwritten when multiple changes exist."""
        search_url = "https://gerrit.example.com/q/message:%22%2342%22"
        gerrit_info = GerritInfo(
            reviewer_emails=[], labels={},
            open_count=1, total_count=2, search_url=search_url,
        )
        existing = (
            f"[#1]({self.REDMINE_URL}/issues/1)\n"
            f"[Gerrit Review]({self.GERRIT_URL})"
        )
        result = _upsert_description(
            existing, 1, self.REDMINE_URL, self.GERRIT_URL, gerrit_info=gerrit_info,
        )
        lines = result.split("\n")
        assert "[Gerrit Search]" in lines[1]
        assert "[Gerrit Review]" not in result

    def test_existing_search_link_updated_with_new_counts(self):
        """An existing [Gerrit Search] line is updated when counts change."""
        search_url = "https://gerrit.example.com/q/message:%22%2342%22"
        existing = (
            f"[#1]({self.REDMINE_URL}/issues/1)\n"
            f"[Gerrit Search]({search_url}) \u2014 1 open / 2 total"
        )
        gerrit_info = GerritInfo(
            reviewer_emails=[], labels={},
            open_count=0, total_count=2, search_url=search_url,
        )
        result = _upsert_description(
            existing, 1, self.REDMINE_URL, self.GERRIT_URL, gerrit_info=gerrit_info,
        )
        lines = result.split("\n")
        assert lines[1] == f"[Gerrit Search]({search_url}) \u2014 0 open / 2 total"


class TestSyncGerritReviewers:
    def _card(self, **kwargs):
        defaults = dict(id="c1", name="[#1] T", list_id="l1", list_name="Backlog")
        defaults.update(kwargs)
        return CardInfo(**defaults)

    def _ticket_with_gerrit(self, reviewer_emails):
        ticket = TicketInfo(id=1, subject="T", status_name="Backlog")
        ticket.gerrit_info = GerritInfo(
            reviewer_emails=reviewer_emails,
            labels={},
        )
        return ticket

    def test_returns_empty_set_when_no_gerrit_info(self):
        ticket = TicketInfo(id=1, subject="T", status_name="Backlog")
        card = self._card()
        planka = MagicMock()
        result = _sync_gerrit_reviewers(ticket, card, {}, planka)
        assert result == set()
        planka.add_card_membership.assert_not_called()

    def test_adds_reviewer_when_email_known(self):
        ticket = self._ticket_with_gerrit(["alice@example.com"])
        card = self._card()
        planka = MagicMock()
        result = _sync_gerrit_reviewers(ticket, card, {"alice@example.com": "u1"}, planka)
        assert result == {"u1"}
        planka.add_card_membership.assert_called_once_with("c1", "u1")

    def test_skips_unknown_email(self):
        ticket = self._ticket_with_gerrit(["unknown@example.com"])
        card = self._card()
        planka = MagicMock()
        result = _sync_gerrit_reviewers(ticket, card, {"alice@example.com": "u1"}, planka)
        assert result == set()
        planka.add_card_membership.assert_not_called()

    def test_no_duplicate_add_when_already_member(self):
        ticket = self._ticket_with_gerrit(["alice@example.com"])
        card = self._card(membership_ids={"u1": "m1"})
        planka = MagicMock()
        result = _sync_gerrit_reviewers(ticket, card, {"alice@example.com": "u1"}, planka)
        assert result == {"u1"}
        planka.add_card_membership.assert_not_called()

    def test_skips_reviewer_manually_removed_by_human(self):
        """If the bot previously added a reviewer but a human removed them, don't re-add."""
        ticket = self._ticket_with_gerrit(["alice@example.com"])
        # alice is not currently on the card but was previously bot-added
        card = self._card(bot_added_member_ids={"u1"})
        planka = MagicMock()
        result = _sync_gerrit_reviewers(ticket, card, {"alice@example.com": "u1"}, planka)
        assert result == {"u1"}
        planka.add_card_membership.assert_not_called()

    def test_adds_reviewer_never_seen_before(self):
        """A new Gerrit reviewer (never bot-added) is added even after human changes."""
        ticket = self._ticket_with_gerrit(["alice@example.com"])
        card = self._card()  # no membership, no bot_added_member_ids
        planka = MagicMock()
        result = _sync_gerrit_reviewers(ticket, card, {"alice@example.com": "u1"}, planka)
        assert result == {"u1"}
        planka.add_card_membership.assert_called_once_with("c1", "u1")


class TestGerritReviewerProtection:
    """Gerrit-added reviewers are not removed in Case 1."""

    def _card(self, **kwargs):
        defaults = dict(
            id="c1",
            name="[#1] T",
            list_id="l1",
            list_name="Backlog",
            ticket_id=1,
            description="[#1](http://r/issues/1)",
        )
        defaults.update(kwargs)
        return CardInfo(**defaults)

    def _ticket(self, **kwargs):
        defaults = dict(id=1, subject="T", status_name="Backlog")
        defaults.update(kwargs)
        return TicketInfo(**defaults)

    def test_gerrit_reviewer_not_removed_in_case1(self):
        """Bot-added Gerrit reviewer is kept even when not in Redmine roles."""
        planka = MagicMock()
        ticket = self._ticket(
            last_human_change=time.time(),
            gerrit_info=GerritInfo(reviewer_emails=["alice@example.com"], labels={}),
        )
        card = self._card(
            membership_ids={"u1": "m1"},
            bot_added_member_ids={"u1"},
        )

        reconcile_pair(
            ticket,
            card,
            {"l1": "Backlog"},
            {"alice@example.com": "u1"},
            planka,
            MagicMock(),
            redmine_url="http://r",
            planka_url="http://p",
            user_display_names={},
        )

        planka.remove_card_membership.assert_not_called()

    def test_non_gerrit_bot_added_member_still_removed(self):
        """Bot-added member not in Gerrit reviewers or Redmine roles is removed."""
        planka = MagicMock()
        ticket = self._ticket(
            last_human_change=time.time(),
            gerrit_info=GerritInfo(reviewer_emails=["alice@example.com"], labels={}),
        )
        # u1=alice (Gerrit reviewer, kept), u2=bob (bot-added, not in any role, removed)
        card = self._card(
            membership_ids={"u1": "m1", "u2": "m2"},
            bot_added_member_ids={"u1", "u2"},
        )

        reconcile_pair(
            ticket,
            card,
            {"l1": "Backlog"},
            {"alice@example.com": "u1", "bob@example.com": "u2"},
            planka,
            MagicMock(),
            redmine_url="http://r",
            planka_url="http://p",
            user_display_names={},
        )

        planka.remove_card_membership.assert_called_once_with("c1", "u2")
