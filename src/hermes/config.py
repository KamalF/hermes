from __future__ import annotations

import os
from dataclasses import dataclass


def _parse_ssl_verify(value: str) -> str | bool:
    """Parse GERRIT_SSL_VERIFY env var.

    Empty/unset → True (default verify)
    "false" / "0" → False (disable verify)
    Any other string → treated as a CA bundle path
    """
    if not value:
        return True
    if value.lower() in ("false", "0"):
        return False
    return value


@dataclass(frozen=True)
class Settings:
    redmine_url: str
    redmine_api_key: str
    redmine_bot_user_id: int
    planka_url: str
    planka_api_token: str
    planka_bot_user_id: str
    cron_interval_minutes: int = 5
    planka_users_file: str = "planka_users.json"
    redmine_users_file: str = "redmine_users.json"
    gerrit_url: str | None = None
    gerrit_username: str | None = None
    gerrit_http_password: str | None = None
    gerrit_labels: str = "Code-Review,Verified"
    gerrit_ssl_verify: str | bool = True

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            redmine_url=os.environ["REDMINE_URL"],
            redmine_api_key=os.environ["REDMINE_API_KEY"],
            redmine_bot_user_id=int(os.environ["REDMINE_BOT_USER_ID"]),
            planka_url=os.environ["PLANKA_URL"],
            planka_api_token=os.environ["PLANKA_API_TOKEN"],
            planka_bot_user_id=os.environ["PLANKA_BOT_USER_ID"],
            cron_interval_minutes=int(os.environ.get("CRON_INTERVAL_MINUTES", "5")),
            planka_users_file=os.environ.get("PLANKA_USERS_FILE", "planka_users.json"),
            redmine_users_file=os.environ.get("REDMINE_USERS_FILE", "redmine_users.json"),
            gerrit_url=os.environ.get("GERRIT_URL"),
            gerrit_username=os.environ.get("GERRIT_USERNAME"),
            gerrit_http_password=os.environ.get("GERRIT_HTTP_PASSWORD"),
            gerrit_labels=os.environ.get("GERRIT_LABELS", "Code-Review,Verified"),
            gerrit_ssl_verify=_parse_ssl_verify(os.environ.get("GERRIT_SSL_VERIFY", "")),
        )
