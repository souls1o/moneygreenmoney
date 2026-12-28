from __future__ import annotations

from casino.config.settings import Settings
from casino.domain.records import GuildConfigRecord
from casino.domain.staff import ALL_STAFF_COMMAND_KEYS
from casino.errors import PermissionDeniedError


class PermissionService:
    def __init__(self, settings: Settings) -> None:
        self._developer_id = settings.developer_user_id
        self._admin_roles = settings.admin_role_id_set()
        self._house_stats_roles = settings.house_stats_role_id_set()

    def is_developer(self, user_id: int) -> bool:
        return self._developer_id is not None and user_id == self._developer_id

    def is_admin(self, user_id: int, role_ids: list[int], config: GuildConfigRecord | None = None) -> bool:
        if self.is_developer(user_id):
            return True
        if any(role_id in self._admin_roles for role_id in role_ids):
            return True
        if config is not None and config.admin_role_id:
            return int(config.admin_role_id) in role_ids
        return False

    def can_view_house_stats(
        self,
        user_id: int,
        role_ids: list[int],
        config: GuildConfigRecord | None = None,
    ) -> bool:
        if self.is_admin(user_id, role_ids, config):
            return True
        if self.can_use_staff_command(user_id, role_ids, "housestats", config):
            return True
        return any(role_id in self._house_stats_roles for role_id in role_ids)

    def can_use_staff_command(
        self,
        user_id: int,
        role_ids: list[int],
        command: str,
        config: GuildConfigRecord | None = None,
        *,
        administrator: bool = False,
    ) -> bool:
        if self.is_developer(user_id) or administrator:
            return True
        if any(role_id in self._admin_roles for role_id in role_ids):
            return True
        if config is None:
            return False
        if config.admin_role_id and int(config.admin_role_id) in role_ids:
            allowed = (
                list(ALL_STAFF_COMMAND_KEYS)
                if config.admin_commands is None
                else config.admin_commands
            )
            if command in allowed:
                return True
        if config.support_role_id and int(config.support_role_id) in role_ids:
            if command in (config.support_commands or []):
                return True
        return False

    def can_use_any_staff_command(
        self,
        user_id: int,
        role_ids: list[int],
        config: GuildConfigRecord | None = None,
        *,
        administrator: bool = False,
    ) -> bool:
        if self.is_developer(user_id) or administrator or self.is_admin(user_id, role_ids, config):
            return True
        return any(
            self.can_use_staff_command(user_id, role_ids, command, config, administrator=administrator)
            for command in ALL_STAFF_COMMAND_KEYS
        )

    def require_admin(
        self,
        user_id: int,
        role_ids: list[int],
        config: GuildConfigRecord | None = None,
    ) -> None:
        if not self.is_admin(user_id, role_ids, config):
            raise PermissionDeniedError("This command is restricted to admins.")

    def require_staff_command(
        self,
        user_id: int,
        role_ids: list[int],
        command: str,
        config: GuildConfigRecord | None = None,
        *,
        administrator: bool = False,
    ) -> None:
        if not self.can_use_staff_command(
            user_id,
            role_ids,
            command,
            config,
            administrator=administrator,
        ):
            raise PermissionDeniedError("You do not have permission to use this command.")

    def require_house_stats_viewer(
        self,
        user_id: int,
        role_ids: list[int],
        config: GuildConfigRecord | None = None,
    ) -> None:
        if not self.can_view_house_stats(user_id, role_ids, config):
            raise PermissionDeniedError("You do not have permission to view house stats.")
