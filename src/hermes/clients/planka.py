from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass
from typing import Any

import httpx

from hermes.models import CardInfo, parse_ticket_id

logger = logging.getLogger(__name__)


@dataclass
class PlankaBoard:
    id: str
    name: str
    lists: dict[str, str]  # list_id -> list_name
    cards: list[CardInfo]
    users: dict[str, str]  # email -> user_id
    user_display_names: dict[str, str]  # user_id -> display name


class PlankaClient:
    def __init__(self, base_url: str, api_token: str) -> None:
        self._base_url = base_url.rstrip("/")
        ssl_context = ssl.create_default_context()
        ssl_context.verify_flags &= ~0x20  # X509_V_FLAG_X509_STRICT
        self._http = httpx.Client(
            base_url=self._base_url,
            headers={"Authorization": f"Bearer {api_token}"},
            timeout=30.0,
            verify=ssl_context,
        )

    def _get(self, path: str) -> dict[str, Any]:
        resp = self._http.get(path)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path: str, json: dict | None = None) -> dict[str, Any]:
        resp = self._http.post(path, json=json or {})
        resp.raise_for_status()
        return resp.json()

    def _patch(self, path: str, json: dict) -> dict[str, Any]:
        resp = self._http.patch(path, json=json)
        resp.raise_for_status()
        return resp.json()

    def _delete(self, path: str) -> None:
        resp = self._http.delete(path)
        resp.raise_for_status()

    def fetch_my_boards(self, bot_user_id: str) -> list[str]:
        """Return board IDs where the bot user is a member."""
        data = self._get("/api/projects")
        included = data.get("included", {})

        board_memberships = included.get("boardMemberships", [])
        bot_board_ids = {
            bm["boardId"] for bm in board_memberships if str(bm["userId"]) == str(bot_user_id)
        }

        boards = included.get("boards", [])
        return [b["id"] for b in boards if b["id"] in bot_board_ids]

    def fetch_board(self, board_id: str) -> PlankaBoard:
        """Fetch board with lists, cards, labels, and memberships."""
        data = self._get(f"/api/boards/{board_id}")
        included = data.get("included", {})
        item = data.get("item", data)

        lists_raw = included.get("lists", [])
        lists = {lst["id"]: lst["name"] for lst in lists_raw if lst.get("name")}
        list_types = {lst["id"]: lst.get("type", "") for lst in lists_raw}

        card_memberships = included.get("cardMemberships", [])
        memberships_by_card: dict[str, dict[str, str]] = {}
        for cm in card_memberships:
            card_id = cm["cardId"]
            memberships_by_card.setdefault(card_id, {})[cm["userId"]] = cm["id"]

        cards_raw = included.get("cards", [])
        cards = []
        for c in cards_raw:
            card = CardInfo(
                id=c["id"],
                name=c["name"],
                list_id=c["listId"],
                list_name=lists.get(c["listId"], ""),
                list_type=list_types.get(c["listId"], ""),
                ticket_id=parse_ticket_id(c["name"]),
                membership_ids=memberships_by_card.get(c["id"], {}),
                description=c.get("description", "") or "",
            )
            cards.append(card)

        users_raw = included.get("users", [])
        users = {u["email"]: u["id"] for u in users_raw if u.get("email")}
        user_display_names = {
            u["id"]: u.get("name") or u.get("username", u["id"])
            for u in users_raw
        }

        board_name = item.get("name", "")
        return PlankaBoard(
            id=board_id,
            name=board_name,
            lists=lists,
            cards=cards,
            users=users,
            user_display_names=user_display_names,
        )

    def fetch_card_actions(self, card_id: str) -> list[dict[str, Any]]:
        """Fetch action history for a card."""
        data = self._get(f"/api/cards/{card_id}/actions")
        return data.get("items", [])

    def update_card(self, card_id: str, **fields: Any) -> dict[str, Any]:
        if "listId" in fields and "position" not in fields:
            fields["position"] = 0
        data = self._patch(f"/api/cards/{card_id}", json=fields)
        return data.get("item", data)

    def add_card_membership(self, card_id: str, user_id: str) -> dict[str, Any]:
        data = self._post(f"/api/cards/{card_id}/card-memberships", json={"userId": user_id})
        return data.get("item", data)

    def remove_card_membership(self, card_id: str, user_id: str) -> None:
        self._delete(f"/api/cards/{card_id}/card-memberships/userId:{user_id}")

    def create_comment(self, card_id: str, text: str) -> dict[str, Any]:
        data = self._post(f"/api/cards/{card_id}/comment-actions", json={"text": text})
        return data.get("item", data)

    def close(self) -> None:
        self._http.close()
