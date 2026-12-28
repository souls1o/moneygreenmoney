from __future__ import annotations

STAFF_COMMANDS: tuple[tuple[str, str], ...] = (
    ("admin:credit", "/admin credit"),
    ("admin:debit", "/admin debit"),
    ("admin:cancel", "/admin cancel"),
    ("admin:expire", "/admin expire"),
    ("admin:remove-weekly", "/admin remove-weekly"),
    ("admin:fix-invites", "/admin fix-invites"),
    ("admin:house", "/admin house"),
    ("admin:fund-house", "/admin fund-house"),
    ("admin:config", "/admin config"),
    ("admin:post", "/admin post"),
    ("admin:grant-role", "/admin grant-role"),
    ("check_balance", "/check_balance"),
    ("credit_deposit", "/credit_deposit"),
    ("complete_withdrawal", "/complete_withdrawal"),
    ("housestats", "/housestats"),
    ("reset_housestats", "/reset_housestats"),
    ("clear_housebal", "/clear_housebal"),
    ("admin_rain", "/admin_rain"),
)

ALL_STAFF_COMMAND_KEYS: tuple[str, ...] = tuple(key for key, _label in STAFF_COMMANDS)
STAFF_COMMAND_LABELS: dict[str, str] = {key: label for key, label in STAFF_COMMANDS}


def normalize_staff_commands(values: list[str] | tuple[str, ...] | None) -> list[str] | None:
    if values is None:
        return None
    allowed = set(ALL_STAFF_COMMAND_KEYS)
    cleaned: list[str] = []
    for value in values:
        key = str(value).strip()
        if key in allowed and key not in cleaned:
            cleaned.append(key)
    return cleaned
