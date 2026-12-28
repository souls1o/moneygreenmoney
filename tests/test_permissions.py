from types import SimpleNamespace

import pytest

from casino.domain.records import GuildConfigRecord
from casino.errors import PermissionDeniedError
from casino.services.permission_service import PermissionService


def test_developer_user_id_is_admin() -> None:
    settings = SimpleNamespace(
        developer_user_id=1200,
        admin_role_id_set=lambda: frozenset({9}),
        house_stats_role_id_set=lambda: frozenset({7}),
    )
    permissions = PermissionService(settings)  # type: ignore[arg-type]
    assert permissions.is_admin(1200, [])
    assert not permissions.is_admin(1, [])
    assert permissions.is_admin(1, [9])


def test_require_admin_rejects_everyone_else() -> None:
    settings = SimpleNamespace(
        developer_user_id=1200,
        admin_role_id_set=lambda: frozenset(),
        house_stats_role_id_set=lambda: frozenset(),
    )
    permissions = PermissionService(settings)  # type: ignore[arg-type]
    with pytest.raises(PermissionDeniedError):
        permissions.require_admin(1, [])


def test_house_stats_role_can_view_but_is_not_admin() -> None:
    settings = SimpleNamespace(
        developer_user_id=1200,
        admin_role_id_set=lambda: frozenset({9}),
        house_stats_role_id_set=lambda: frozenset({1572774853726044210}),
    )
    permissions = PermissionService(settings)  # type: ignore[arg-type]
    viewer = 1572774853726044210
    assert permissions.can_view_house_stats(1, [viewer])
    assert not permissions.is_admin(1, [viewer])
    permissions.require_house_stats_viewer(1, [viewer])
    with pytest.raises(PermissionDeniedError):
        permissions.require_house_stats_viewer(1, [])


def test_guild_admin_role_gets_default_staff_commands() -> None:
    settings = SimpleNamespace(
        developer_user_id=1200,
        admin_role_id_set=lambda: frozenset(),
        house_stats_role_id_set=lambda: frozenset(),
    )
    permissions = PermissionService(settings)  # type: ignore[arg-type]
    config = GuildConfigRecord(guild_id="1", admin_role_id="44")
    assert permissions.can_use_staff_command(1, [44], "admin:credit", config)
    assert permissions.is_admin(1, [44], config)
    assert not permissions.can_use_staff_command(1, [45], "admin:credit", config)


def test_support_role_only_gets_assigned_commands() -> None:
    settings = SimpleNamespace(
        developer_user_id=1200,
        admin_role_id_set=lambda: frozenset(),
        house_stats_role_id_set=lambda: frozenset(),
    )
    permissions = PermissionService(settings)  # type: ignore[arg-type]
    config = GuildConfigRecord(
        guild_id="1",
        support_role_id="55",
        support_commands=["check_balance"],
    )
    assert permissions.can_use_staff_command(1, [55], "check_balance", config)
    assert not permissions.can_use_staff_command(1, [55], "admin:credit", config)
