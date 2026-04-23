from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

from hermes.clients.gerrit import GerritClient
from hermes.clients.planka import PlankaClient
from hermes.clients.redmine import RedmineClient
from hermes.config import Settings
from hermes.models import CardInfo, TicketInfo
from hermes.sync.matching import match_tickets_to_cards
from hermes.sync.reconciler import reconcile_pair

logger = logging.getLogger(__name__)


class SyncEngine:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._planka = PlankaClient(settings.planka_url, settings.planka_api_token)
        self._redmine = RedmineClient(
            settings.redmine_url, settings.redmine_api_key, settings.redmine_bot_user_id,
            users_file=settings.redmine_users_file,
        )
        try:
            with open(settings.planka_users_file) as f:
                self._planka_users: dict[str, str] = json.load(f)
            logger.info("Loaded %d users from %s", len(self._planka_users), settings.planka_users_file)
        except FileNotFoundError:
            self._planka_users = {}
            logger.warning("Planka users file %r not found, falling back to board members", settings.planka_users_file)

        if settings.gerrit_url and settings.gerrit_username and settings.gerrit_http_password:
            label_names = [s.strip() for s in settings.gerrit_labels.split(",") if s.strip()]
            self._gerrit: GerritClient | None = GerritClient(
                settings.gerrit_url,
                settings.gerrit_username,
                settings.gerrit_http_password,
                ssl_verify=settings.gerrit_ssl_verify,
            )
            self._gerrit_label_names: list[str] = label_names
        else:
            self._gerrit = None
            self._gerrit_label_names = []

    def run(self) -> None:
        """Execute one full sync cycle."""
        logger.info("Starting sync run")
        try:
            board_ids = self._planka.fetch_my_boards(self._settings.planka_bot_user_id)
            logger.info("Discovered %d boards where bot is a member", len(board_ids))

            seen: set[str] = set()
            for board_id in board_ids:
                if board_id in seen:
                    logger.warning("Duplicate board %s, skipping", board_id)
                    continue
                seen.add(board_id)
                try:
                    self._sync_board(board_id)
                except Exception:
                    logger.exception("Failed to sync board %s", board_id)
        finally:
            self._planka.close()
            if self._gerrit:
                self._gerrit.close()
        logger.info("Sync run complete")

    def _sync_board(self, board_id: str) -> None:
        lookback = self._settings.cron_interval_minutes * 2

        # Fetch Planka board state
        planka_board = self._planka.fetch_board(board_id)
        logger.info(
            "Fetched Planka board %r with %d cards",
            planka_board.name,
            len(planka_board.cards),
        )

        # Collect cards with [#ID] prefix
        managed_cards = [c for c in planka_board.cards if c.ticket_id is not None]
        if not managed_cards:
            logger.info("No [#ID] cards on board %r, skipping", planka_board.name)
            return

        # Fetch each corresponding Redmine ticket
        tickets = []
        invalid_cards = []
        for card in managed_cards:
            ticket = self._redmine.fetch_ticket(card.ticket_id, lookback_minutes=lookback)
            if ticket is not None:
                tickets.append(ticket)
            else:
                invalid_cards.append(card)

        # Post warning comments for cards with invalid ticket IDs
        for card in invalid_cards:
            self._warn_invalid_ticket(card)

        # Enrich cards with action history for change attribution
        bot_user_id = self._settings.planka_bot_user_id
        cutoff = datetime.now(tz=UTC) - timedelta(minutes=lookback)
        for card in managed_cards:
            self._enrich_card_actions(card, bot_user_id, cutoff)

        # Enrich tickets with live Gerrit data
        for ticket in tickets:
            self._enrich_ticket_gerrit(ticket)

        # Use static user map if loaded, otherwise fall back to board members
        planka_users = self._planka_users or planka_board.users

        # Match tickets to cards (only use matched pairs)
        match_result = match_tickets_to_cards(tickets, managed_cards)

        # Reconcile matched pairs (cases 1-3)
        for ticket, card in match_result.matched:
            try:
                reconcile_pair(
                    ticket,
                    card,
                    planka_board.lists,
                    planka_users,
                    self._planka,
                    self._redmine,
                    redmine_url=self._settings.redmine_url,
                    planka_url=self._settings.planka_url,
                    user_display_names=planka_board.user_display_names,
                    gerrit_label_names=self._gerrit_label_names or None,
                )
            except Exception:
                logger.exception("Failed to reconcile ticket #%d / card %s", ticket.id, card.id)

    def _enrich_ticket_gerrit(self, ticket: TicketInfo) -> None:
        """Fetch live Gerrit data and attach it to the ticket."""
        if self._gerrit is None or ticket.gerrit_review_url is None:
            return
        try:
            ticket.gerrit_info = self._gerrit.fetch_gerrit_info(
                ticket.gerrit_review_url, ticket.id, self._gerrit_label_names
            )
        except Exception:
            logger.exception("Failed to fetch Gerrit info for ticket #%d", ticket.id)

    def _warn_invalid_ticket(self, card: CardInfo) -> None:
        """Post a warning comment on a card whose ticket ID was not found in Redmine."""
        warning = f"Warning: Redmine ticket #{card.ticket_id} was not found."
        try:
            # Check if we already posted this warning
            actions = self._planka.fetch_card_actions(card.id)
            for action in actions:
                if action.get("type") == "commentCard":
                    text = action.get("data", {}).get("text", "")
                    if text == warning:
                        logger.debug(
                            "Warning already posted on card %s for ticket #%s",
                            card.id,
                            card.ticket_id,
                        )
                        return
            self._planka.create_comment(card.id, warning)
            logger.warning(
                "Posted invalid ticket warning on card %s for ticket #%s",
                card.id,
                card.ticket_id,
            )
        except Exception:
            logger.exception("Failed to post warning on card %s", card.id)

    def _enrich_card_actions(
        self,
        card: CardInfo,
        bot_user_id: str,
        cutoff: datetime,
    ) -> None:
        """Fetch card actions and set last_human_change, moved_from_list_name,
        and bot_added_member_ids."""
        try:
            actions = self._planka.fetch_card_actions(card.id)
        except Exception:
            logger.debug("Could not fetch actions for card %s", card.id)
            return

        most_recent_move_ts: float | None = None

        actions.sort(key=lambda a: a.get("createdAt", ""))

        for action in actions:
            user_id = action.get("userId", "")
            created = action.get("createdAt", "")
            action_type = action.get("type", "")
            is_bot = str(user_id) == str(bot_user_id)

            # Track bot-added/removed members (full history, no cutoff)
            if is_bot and action_type == "addMemberToCard":
                member_uid = action.get("data", {}).get("user", {}).get("id")
                if member_uid:
                    card.bot_added_member_ids.add(str(member_uid))
            elif is_bot and action_type == "removeMemberFromCard":
                member_uid = action.get("data", {}).get("user", {}).get("id")
                if member_uid:
                    card.bot_added_member_ids.discard(str(member_uid))

            if not created:
                continue

            ts = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if ts < cutoff:
                continue

            if not is_bot:
                action_ts = ts.timestamp()
                if card.last_human_change is None or action_ts > card.last_human_change:
                    card.last_human_change = action_ts
                    card.last_human_actor_id = str(user_id)

                # Track the most recent move action's "from" list
                if action_type == "moveCard":
                    from_list = action.get("data", {}).get("fromList", {}).get("name")
                    is_newer = most_recent_move_ts is None or action_ts > most_recent_move_ts
                    if from_list and is_newer:
                        most_recent_move_ts = action_ts
                        card.moved_from_list_name = from_list

