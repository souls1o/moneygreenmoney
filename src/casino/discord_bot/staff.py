from __future__ import annotations

import discord

from casino.container import AppContainer
from casino.domain.records import GuildConfigRecord
from casino.errors import PermissionDeniedError


def interaction_role_ids(interaction: discord.Interaction) -> list[int]:
    if isinstance(interaction.user, discord.Member):
        return [role.id for role in interaction.user.roles]
    return []


def interaction_is_administrator(interaction: discord.Interaction) -> bool:
    return isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator


async def guild_config_for(interaction: discord.Interaction, container: AppContainer) -> GuildConfigRecord | None:
    if interaction.guild_id is None:
        return None
    return await container.guild_configs.get(str(interaction.guild_id))


async def require_staff_command(
    interaction: discord.Interaction,
    container: AppContainer,
    command: str,
) -> GuildConfigRecord | None:
    config = await guild_config_for(interaction, container)
    container.permissions.require_staff_command(
        interaction.user.id,
        interaction_role_ids(interaction),
        command,
        config,
        administrator=interaction_is_administrator(interaction),
    )
    return config


async def can_use_staff_command(
    interaction: discord.Interaction,
    container: AppContainer,
    command: str,
) -> bool:
    config = await guild_config_for(interaction, container)
    return container.permissions.can_use_staff_command(
        interaction.user.id,
        interaction_role_ids(interaction),
        command,
        config,
        administrator=interaction_is_administrator(interaction),
    )


async def can_see_staff_help(interaction: discord.Interaction, container: AppContainer) -> bool:
    config = await guild_config_for(interaction, container)
    role_ids = interaction_role_ids(interaction)
    if container.permissions.can_use_any_staff_command(
        interaction.user.id,
        role_ids,
        config,
        administrator=interaction_is_administrator(interaction),
    ):
        return True
    return container.permissions.can_view_house_stats(interaction.user.id, role_ids, config)


def staff_denied_message(error: PermissionDeniedError) -> str:
    return str(error)
