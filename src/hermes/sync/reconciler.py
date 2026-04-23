from __future__ import annotations

import logging
import re

import httpx

from hermes.clients.planka import PlankaClient
from hermes.clients.redmine import RedmineClient
from hermes.models import CardInfo, ChangeOrigin, TicketInfo
from hermes.sync.matching import format_card_name

logger = logging.getLogger(__name__)

_JUST_ID_RE = re.compile(r"^\[#\d+\]\s*$")
_TICKET_LINK_RE = re.compile(r"^\[#\d+\]\(")
_GERRIT_LINE_RE = re.compile(r"^\[Gerrit (?:Review|Search)\]\(")
_GERRIT_LABELS_HEADER_RE = re.compile(r"^\*\*Gerrit Labels\*\*\s*$")


def _determine_origin(
    ticket: TicketInfo,
    card: CardInfo,
) -> tuple[ChangeOrigin, ChangeOrigin]:
    """Determine who last changed each side (human or bot/none)."""
    redmine_origin = ChangeOrigin.HUMAN if ticket.last_human_change else ChangeOrigin.BOT
    planka_origin = ChangeOrigin.HUMAN if card.last_human_change else ChangeOrigin.BOT

    # If both have human changes, the more recent one "wins"
    if ticket.last_human_change and card.last_human_change:
        if ticket.last_human_change >= card.last_human_change:
            return ChangeOrigin.HUMAN, ChangeOrigin.BOT
        else:
            return ChangeOrigin.BOT, ChangeOrigin.HUMAN

    return redmine_origin, planka_origin


def _resolve_list_id(
    status_name: str,
    lists: dict[str, str],
) -> str | None:
    """Find the Planka list ID whose name starts with the Redmine status name (case-insensitive)."""
    status_lower = status_name.lower()
    for list_id, list_name in lists.items():
        if list_name.lower().startswith(status_lower):
            return list_id
    return None


def _resolve_user_id(
    email: str | None,
    planka_users: dict[str, str],
) -> str | None:
    """Find Planka user ID by email. planka_users is email->user_id."""
    if email is None:
        return None
    return planka_users.get(email)


def _upsert_description(
    current: str,
    ticket_id: int,
    redmine_url: str,
    gerrit_review_url: str | None,
    gerrit_info=None,
    gerrit_label_names=None,
) -> str:
    """Return description with ticket/Gerrit links and label block upserted at the top."""
    ticket_line = f"[#{ticket_id}]({redmine_url}/issues/{ticket_id})"
    lines = current.split("\n") if current else []

    ticket_idx = next((i for i, l in enumerate(lines) if _TICKET_LINK_RE.match(l)), None)
    gerrit_idx = next((i for i, l in enumerate(lines) if _GERRIT_LINE_RE.match(l)), None)

    if ticket_idx is not None:
        lines[ticket_idx] = ticket_line
    else:
        lines.insert(0, ticket_line)
        if gerrit_idx is not None:
            gerrit_idx += 1
        ticket_idx = 0

    if gerrit_review_url:
        if gerrit_info and gerrit_info.search_url:
            gerrit_line = (
                f"[Gerrit Search]({gerrit_info.search_url})"
                f" \u2014 {gerrit_info.open_count} open / {gerrit_info.total_count} total"
            )
        else:
            gerrit_line = f"[Gerrit Review]({gerrit_review_url})"
        if gerrit_idx is not None:
            lines[gerrit_idx] = gerrit_line
        else:
            lines.insert(ticket_idx + 1, gerrit_line)
    elif gerrit_idx is not None:
        lines.pop(gerrit_idx)
        gerrit_idx = None

    # Determine insertion point for the labels block
    if gerrit_review_url:
        labels_insert_after = gerrit_idx if gerrit_idx is not None else ticket_idx + 1
    else:
        labels_insert_after = ticket_idx

    # Manage the labels block (header line + values line)
    header_idx = next((i for i, l in enumerate(lines) if _GERRIT_LABELS_HEADER_RE.match(l)), None)
    has_labels = gerrit_info is not None and bool(gerrit_info.labels)

    if has_labels:
        if gerrit_label_names:
            ordered_items = [
                (k, gerrit_info.labels[k]) for k in gerrit_label_names if k in gerrit_info.labels
            ]
        else:
            ordered_items = list(gerrit_info.labels.items())
        values_line = "  ".join(f"{k}: {v}" for k, v in ordered_items)

        if header_idx is not None:
            lines[header_idx] = "**Gerrit Labels**"
            if header_idx + 1 < len(lines):
                lines[header_idx + 1] = values_line
            else:
                lines.insert(header_idx + 1, values_line)
        else:
            # Insert header then values right after the anchor line
            lines.insert(labels_insert_after + 1, values_line)
            lines.insert(labels_insert_after + 1, "**Gerrit Labels**")
    else:
        if header_idx is not None:
            # Remove values line first (higher index), then header
            if header_idx + 1 < len(lines):
                lines.pop(header_idx + 1)
            lines.pop(header_idx)

    return "\n".join(lines)


def _ensure_complete_name(ticket: TicketInfo, card: CardInfo, planka: PlankaClient) -> None:
    """If the card name is only '[#ID]' with no subject, complete it from the ticket."""
    if _JUST_ID_RE.match(card.name):
        complete_name = format_card_name(ticket)
        planka.update_card(card.id, name=complete_name)
        card.name = complete_name
        logger.info("Completed card name for ticket #%d: %r", ticket.id, complete_name)


def _sync_card_description(
    ticket: TicketInfo,
    card: CardInfo,
    planka: PlankaClient,
    redmine_url: str,
    gerrit_label_names=None,
) -> None:
    """Ensure the card description contains the ticket link, Gerrit link, and label block."""
    new_desc = _upsert_description(
        card.description,
        ticket.id,
        redmine_url,
        ticket.gerrit_review_url,
        gerrit_info=ticket.gerrit_info,
        gerrit_label_names=gerrit_label_names,
    )
    if new_desc != card.description:
        planka.update_card(card.id, description=new_desc)
        card.description = new_desc
        logger.info("Updated description for card %s (ticket #%d)", card.id, ticket.id)


def _sync_gerrit_reviewers(
    ticket: TicketInfo,
    card: CardInfo,
    planka_users: dict[str, str],
    planka: PlankaClient,
) -> set[str]:
    """Add Gerrit reviewers as card members. Returns set of Planka user IDs added."""
    if ticket.gerrit_info is None:
        return set()

    reviewer_ids: set[str] = set()
    for email in ticket.gerrit_info.reviewer_emails:
        user_id = _resolve_user_id(email, planka_users)
        if user_id is None:
            continue
        reviewer_ids.add(user_id)
        if user_id in card.membership_ids:
            continue
        # Skip if the bot previously added this user but a human removed them
        if user_id in card.bot_added_member_ids:
            logger.debug("Skipping Gerrit reviewer %s (%s) — previously removed by a human", email, user_id)
            continue
        try:
            planka.add_card_membership(card.id, user_id)
            logger.info("Added Gerrit reviewer %s (%s) to card %s", email, user_id, card.id)
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "Could not add Gerrit reviewer %s (%s) to card %s: %s",
                email, user_id, card.id, exc.response.status_code,
            )
    return reviewer_ids


def reconcile_pair(
    ticket: TicketInfo,
    card: CardInfo,
    lists: dict[str, str],
    planka_users: dict[str, str],
    planka: PlankaClient,
    redmine: RedmineClient,
    *,
    redmine_url: str,
    planka_url: str,
    user_display_names: dict[str, str],
    gerrit_label_names: list[str] | None = None,
) -> None:
    """Reconcile a matched ticket-card pair (cases 1-3)."""
    # Always: normalize card name and sync description regardless of case
    _ensure_complete_name(ticket, card, planka)
    _sync_card_description(ticket, card, planka, redmine_url, gerrit_label_names=gerrit_label_names)

    # Always: sync Gerrit reviewers (external source, independent of Redmine/Planka conflict)
    gerrit_reviewer_ids = _sync_gerrit_reviewers(ticket, card, planka_users, planka)

    redmine_origin, planka_origin = _determine_origin(ticket, card)

    # Case 3: Both sides last changed by bot → skip Redmine↔Planka sync
    if redmine_origin == ChangeOrigin.BOT and planka_origin == ChangeOrigin.BOT:
        logger.debug("Case 3: Both bot-changed for ticket #%d, skipping Redmine↔Planka sync", ticket.id)
        return

    # Case 1: Last Redmine change by human → update Planka
    if redmine_origin == ChangeOrigin.HUMAN:
        logger.debug("Case 1: Redmine human change for ticket #%d", ticket.id)
        _sync_redmine_to_planka(
            ticket, card, lists, planka_users, planka,
            gerrit_reviewer_ids=gerrit_reviewer_ids,
        )
        return

    # Case 2: Last Planka change by human → attempt Planka→Redmine
    if planka_origin == ChangeOrigin.HUMAN:
        logger.debug("Case 2: Planka human change for ticket #%d", ticket.id)
        _sync_planka_to_redmine(
            ticket, card, lists, planka_users, planka, redmine, planka_url, user_display_names
        )
        return


def _sync_redmine_to_planka(
    ticket: TicketInfo,
    card: CardInfo,
    lists: dict[str, str],
    planka_users: dict[str, str],
    planka: PlankaClient,
    gerrit_reviewer_ids: set[str] | None = None,
) -> None:
    """Case 1: Update Planka card to match Redmine ticket."""
    target_list_id = _resolve_list_id(ticket.status_name, lists)

    expected_name = format_card_name(ticket)
    updates: dict[str, object] = {}

    if target_list_id is None:
        logger.warning(
            "No matching list for Redmine status %r on ticket #%d, skipping list update",
            ticket.status_name,
            ticket.id,
        )
    else:
        if card.list_id != target_list_id:
            updates["listId"] = target_list_id
        if card.name != expected_name:
            updates["name"] = expected_name

        if updates:
            planka.update_card(card.id, **updates)
            logger.info("Updated card %s for ticket #%d: %s", card.id, ticket.id, list(updates.keys()))

    # Sync members: add expected, remove bot-added members no longer in Redmine roles
    expected = set()
    for role, email in [("assignee", ticket.assignee_email), ("tester", ticket.tester_email)]:
        user_id = _resolve_user_id(email, planka_users)
        if user_id:
            expected.add(user_id)
            if user_id not in card.membership_ids:
                planka.add_card_membership(card.id, user_id)
                logger.info("Added Redmine %s %s to card %s", role, user_id, card.id)

    # Protect Gerrit-added reviewers from removal
    if gerrit_reviewer_ids:
        expected.update(gerrit_reviewer_ids)

    # Remove bot-added members that are no longer assignee/tester (or Gerrit reviewer)
    for member_uid in card.membership_ids:
        if member_uid not in expected and member_uid in card.bot_added_member_ids:
            planka.remove_card_membership(card.id, member_uid)
            logger.info("Removed bot-added member %s from card %s", member_uid, card.id)


def _build_actor_note(
    card: CardInfo,
    planka_url: str,
    user_display_names: dict[str, str],
) -> str:
    actor_name = (
        user_display_names.get(card.last_human_actor_id, "a Planka user")
        if card.last_human_actor_id
        else "a Planka user"
    )
    card_url = f"{planka_url}/cards/{card.id}"
    return f"Triggered by {actor_name} on Planka — {card_url}"


def _compute_member_updates(
    ticket: TicketInfo,
    card: CardInfo,
    planka_users: dict[str, str],
    redmine: RedmineClient,
) -> tuple[dict, list[str]]:
    """Compute which Redmine member fields need updating to match the Planka card.

    Returns (kwargs, log_msgs) where kwargs can be spread into redmine.update_ticket().
    Does not call the Redmine API.
    """
    kwargs: dict = {}
    logs: list[str] = []

    uid_to_email = {uid: email for email, uid in planka_users.items()}
    card_member_uids = set(card.membership_ids.keys())

    assignee_uid = _resolve_user_id(ticket.assignee_email, planka_users)
    tester_uid = _resolve_user_id(ticket.tester_email, planka_users)

    logger.debug(
        "member_updates ticket #%d: assignee=%r (uid=%r) tester=%r (uid=%r) card_members=%s",
        ticket.id, ticket.assignee_email, assignee_uid,
        ticket.tester_email, tester_uid, card_member_uids,
    )

    # Compute desired assignee by inspecting card membership
    desired_assignee_email = ticket.assignee_email
    if assignee_uid and assignee_uid not in card_member_uids:
        desired_assignee_email = None  # Current assignee was removed from card

    if len(card_member_uids) == 1:
        sole_uid = next(iter(card_member_uids))
        sole_email = uid_to_email.get(sole_uid)
        if sole_email and sole_uid != tester_uid:
            desired_assignee_email = sole_email  # Sole non-tester member becomes assignee

    # Only emit an update if the desired state differs from the current state
    if desired_assignee_email != ticket.assignee_email:
        if desired_assignee_email is None:
            kwargs["assignee_id"] = None
            logs.append("cleared assignee")
        else:
            redmine_user_id = redmine.get_user_id_by_email(desired_assignee_email)
            if redmine_user_id:
                kwargs["assignee_id"] = redmine_user_id
                logs.append(f"assignee → {desired_assignee_email}")

    if tester_uid and tester_uid not in card_member_uids:
        kwargs["tester_user_id"] = None
        logs.append("cleared tester")

    return kwargs, logs


def _sync_planka_to_redmine(
    ticket: TicketInfo,
    card: CardInfo,
    lists: dict[str, str],
    planka_users: dict[str, str],
    planka: PlankaClient,
    redmine: RedmineClient,
    planka_url: str,
    user_display_names: dict[str, str],
) -> None:
    """Case 2: Sync a Planka human change to Redmine.

    Writes a status update whenever the card was moved (from any list) to a
    list whose name matches a Redmine status — including the case where the
    current Redmine status has no corresponding Planka list.  If the
    destination list has no matching Redmine status the card position is left
    as-is; member changes are always synced regardless.
    """
    if card.moved_from_list_name is not None:
        status_id = redmine.get_status_id_by_name(card.list_name)
        if status_id is not None:
            member_kwargs, member_logs = _compute_member_updates(ticket, card, planka_users, redmine)
            current_status_id = redmine.get_status_id_by_name(ticket.status_name)
            status_changed = status_id != current_status_id
            if status_changed or member_kwargs:
                note = _build_actor_note(card, planka_url, user_display_names)
                status_kwargs = {"status_id": status_id} if status_changed else {}
                redmine.update_ticket(ticket.id, **status_kwargs, **member_kwargs, note=note)
                log_parts = ([f"status → {card.list_name}"] if status_changed else []) + member_logs
                logger.info("Planka→Redmine: ticket #%d %s", ticket.id, ", ".join(log_parts))
            else:
                logger.debug(
                    "Planka→Redmine: ticket #%d no changes needed (status already %r)",
                    ticket.id, card.list_name,
                )
            return
        else:
            logger.debug(
                "Card %s moved to non-synced list %r — leaving as-is",
                card.id, card.list_name,
            )

    # Card position left as-is; still sync member changes to Redmine
    member_kwargs, member_logs = _compute_member_updates(ticket, card, planka_users, redmine)
    if member_kwargs:
        note = _build_actor_note(card, planka_url, user_display_names)
        redmine.update_ticket(ticket.id, **member_kwargs, note=note)
        logger.info("Planka→Redmine: ticket #%d member changes: %s", ticket.id, ", ".join(member_logs))
    else:
        logger.debug("Planka→Redmine: ticket #%d no member changes needed", ticket.id)
