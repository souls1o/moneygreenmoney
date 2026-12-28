from __future__ import annotations

from dataclasses import dataclass

import discord

from casino.container import AppContainer
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.staff import require_staff_command
from casino.domain.enums import GuildConfigSlot
from casino.domain.records import GuildConfigRecord
from casino.domain.staff import ALL_STAFF_COMMAND_KEYS, STAFF_COMMANDS, normalize_staff_commands
from casino.errors import PermissionDeniedError


@dataclass(frozen=True, slots=True)
class ConfigSection:
    value: str
    label: str
    description: str


CONFIG_SECTIONS: tuple[ConfigSection, ...] = (
    ConfigSection("overview", "Overview", "Current setup at a glance"),
    ConfigSection("coinflip", "Coinflip", "Lobby, outcomes, private tables"),
    ConfigSection("dice", "Dice", "Lobby, outcomes, private tables"),
    ConfigSection("house", "House games", "Blackjack and target outcomes"),
    ConfigSection("tables", "Live tables", "Jackpot and baccarat"),
    ConfigSection("race", "Wager race", "Race, logs, tips, prizes"),
    ConfigSection("rain", "Rain", "Rain channel and ping"),
    ConfigSection("access", "Access", "Verify, member, investor"),
    ConfigSection("roles", "Roles", "Admin and Support roles, commands"),
    ConfigSection("wager_ranks", "Wager ranks", "Roles for lifetime wager amounts"),
    ConfigSection("support", "Support", "Tickets panel, staff, logs"),
    ConfigSection("alerts", "Alerts", "Provably fair and staff alerts"),
)

_TEXT = [discord.ChannelType.text]
_CATEGORY = [discord.ChannelType.category]


class _ConfigSectionSelect(discord.ui.Select):
    def __init__(
        self,
        container: AppContainer,
        embeds: EmbedFactory,
        *,
        current: str,
    ) -> None:
        options = [
            discord.SelectOption(
                label=section.label,
                value=section.value,
                description=section.description,
                default=section.value == current,
            )
            for section in CONFIG_SECTIONS
        ]
        super().__init__(
            placeholder="Choose a config section",
            min_values=1,
            max_values=1,
            options=options,
        )
        self._container = container
        self._embeds = embeds

    async def callback(self, interaction: discord.Interaction) -> None:
        section = str(self.values[0]) if self.values else "overview"
        await _edit_config_panel(interaction, self._container, self._embeds, section=section)


class _ConfigChannelSelect(discord.ui.ChannelSelect):
    def __init__(
        self,
        container: AppContainer,
        embeds: EmbedFactory,
        slot: GuildConfigSlot,
        *,
        placeholder: str,
        channel_types: list[discord.ChannelType],
        section: str,
    ) -> None:
        super().__init__(
            placeholder=placeholder,
            channel_types=channel_types,
            min_values=1,
            max_values=1,
        )
        self._container = container
        self._embeds = embeds
        self._slot = slot
        self._section = section

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _guard_config(interaction, self._container, self._embeds):
            return
        values = self.values
        if not values:
            await _send_config_error(interaction, self._embeds, "Select a channel.")
            return
        if not interaction.response.is_done():
            await interaction.response.defer()
        config = await self._container.guild_configs.set_slot(
            str(interaction.guild_id), self._slot, str(values[0].id)
        )
        panel = build_admin_config(
            self._container,
            self._embeds,
            config,
            section=self._section,
            guild=interaction.guild,
        )
        await interaction.edit_original_response(**panel.edit_kwargs())


class _ConfigRoleSelect(discord.ui.RoleSelect):
    def __init__(
        self,
        container: AppContainer,
        embeds: EmbedFactory,
        slot: GuildConfigSlot,
        *,
        placeholder: str,
        section: str,
    ) -> None:
        super().__init__(
            placeholder=placeholder,
            min_values=0,
            max_values=1,
        )
        self._container = container
        self._embeds = embeds
        self._slot = slot
        self._section = section

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _guard_config(interaction, self._container, self._embeds):
            return
        if not interaction.response.is_done():
            await interaction.response.defer()
        role_id = str(self.values[0].id) if self.values else None
        config = await self._container.guild_configs.set_slot(
            str(interaction.guild_id), self._slot, role_id
        )
        panel = build_admin_config(
            self._container,
            self._embeds,
            config,
            section=self._section,
            guild=interaction.guild,
        )
        await interaction.edit_original_response(**panel.edit_kwargs())


class _ConfigCommandSelect(discord.ui.Select):
    def __init__(
        self,
        container: AppContainer,
        embeds: EmbedFactory,
        *,
        target: str,
        selected: list[str],
    ) -> None:
        options = [
            discord.SelectOption(
                label=label,
                value=key,
                default=key in selected,
            )
            for key, label in STAFF_COMMANDS
        ]
        super().__init__(
            placeholder=f"Commands for {target}",
            min_values=0,
            max_values=len(options),
            options=options,
        )
        self._container = container
        self._embeds = embeds
        self._target = target

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _guard_config(interaction, self._container, self._embeds):
            return
        if not interaction.response.is_done():
            await interaction.response.defer()
        commands = normalize_staff_commands(list(self.values)) or []
        if self._target == "Admin":
            config = await self._container.guild_configs.set_staff_commands(
                str(interaction.guild_id),
                admin_commands=commands,
            )
        else:
            config = await self._container.guild_configs.set_staff_commands(
                str(interaction.guild_id),
                support_commands=commands,
            )
        panel = build_admin_config(
            self._container,
            self._embeds,
            config,
            section="roles",
            guild=interaction.guild,
        )
        await interaction.edit_original_response(**panel.edit_kwargs())


class _WagerRankAddSelect(discord.ui.RoleSelect):
    def __init__(self, container: AppContainer, embeds: EmbedFactory) -> None:
        super().__init__(
            placeholder="Add a wager rank role",
            min_values=1,
            max_values=1,
        )
        self._container = container
        self._embeds = embeds

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _guard_config(interaction, self._container, self._embeds):
            return
        from casino.discord_bot.presentation.modals import WagerRankAmountModal

        role = self.values[0]
        await interaction.response.send_modal(
            WagerRankAmountModal(self._container, self._embeds, str(interaction.guild_id), str(role.id), role.name)
        )


class _WagerRankRemoveSelect(discord.ui.Select):
    def __init__(
        self,
        container: AppContainer,
        embeds: EmbedFactory,
        config: GuildConfigRecord,
        guild: discord.Guild | None,
    ) -> None:
        options = []
        for rank in config.wager_ranks[:25]:
            role = guild.get_role(int(rank.role_id)) if guild is not None else None
            label = role.name if role is not None else f"Role {rank.role_id}"
            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=rank.role_id,
                    description=f"${rank.wager_usd} lifetime wager",
                )
            )
        super().__init__(
            placeholder="Remove a wager rank",
            min_values=1,
            max_values=1,
            options=options,
        )
        self._container = container
        self._embeds = embeds

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _guard_config(interaction, self._container, self._embeds):
            return
        if not interaction.response.is_done():
            await interaction.response.defer()
        role_id = str(self.values[0])
        config = await self._container.guild_configs.remove_wager_rank(str(interaction.guild_id), role_id)
        if interaction.guild is not None:
            from casino.discord_bot.bot import CasinoBot

            bot = interaction.client
            if isinstance(bot, CasinoBot):
                await bot.wager_ranks.strip_role(interaction.guild, role_id)
                await bot.wager_ranks.sync_guild(interaction.guild)
        panel = build_admin_config(
            self._container,
            self._embeds,
            config,
            section="wager_ranks",
            guild=interaction.guild,
        )
        await interaction.edit_original_response(**panel.edit_kwargs())


def build_admin_config(
    container: AppContainer,
    embeds: EmbedFactory,
    config: GuildConfigRecord,
    *,
    section: str = "overview",
    page: int | None = None,
    guild: discord.Guild | None = None,
):
    selected = _section_from_page(page) if page is not None else section
    if selected not in {item.value for item in CONFIG_SECTIONS}:
        selected = "overview"
    builder = embeds.guild_config(config, section=selected, guild=guild)
    builder.add_item(_ConfigSectionSelect(container, embeds, current=selected))
    if selected == "coinflip":
        _add_channel(builder, container, embeds, GuildConfigSlot.OPEN_COINFLIP, "Open coinflips channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.COINFLIP_OUTCOMES, "Coinflip outcomes channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.COINFLIP_CATEGORY, "Coinflip games category", _CATEGORY, selected)
    elif selected == "dice":
        _add_channel(builder, container, embeds, GuildConfigSlot.OPEN_DICE, "Open dice channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.DICE_OUTCOMES, "Dice outcomes channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.DICE_CATEGORY, "Dice games category", _CATEGORY, selected)
    elif selected == "house":
        _add_channel(builder, container, embeds, GuildConfigSlot.BLACKJACK_OUTCOMES, "Blackjack outcomes channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.TARGET_OUTCOMES, "Target outcomes channel", _TEXT, selected)
    elif selected == "tables":
        _add_channel(builder, container, embeds, GuildConfigSlot.JACKPOT, "Jackpot channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.JACKPOT_HISTORY, "Jackpot history channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.BACCARAT, "Baccarat channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.BACCARAT_HISTORY, "Baccarat history channel", _TEXT, selected)
    elif selected == "race":
        _add_channel(builder, container, embeds, GuildConfigSlot.WAGER_RACE, "Weekly wager race channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.WAGER_RACE_HISTORY, "Wager race logs channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.TIPS, "Tips log channel", _TEXT, selected)
        builder.button(
            "Set prizes",
            style=discord.ButtonStyle.primary,
            callback=_wager_race_prizes_callback(container, embeds),
        )
    elif selected == "rain":
        _add_channel(builder, container, embeds, GuildConfigSlot.RAIN, "Rain channel", _TEXT, selected)
        builder.add_item(
            _ConfigRoleSelect(
                container,
                embeds,
                GuildConfigSlot.RAIN_PING,
                placeholder="Rain ping (optional)",
                section=selected,
            )
        )
    elif selected == "access":
        _add_channel(builder, container, embeds, GuildConfigSlot.VERIFY, "Verify channel", _TEXT, selected)
        builder.add_item(
            _ConfigRoleSelect(
                container,
                embeds,
                GuildConfigSlot.MEMBER_ROLE,
                placeholder="Member role",
                section=selected,
            )
        )
        builder.add_item(
            _ConfigRoleSelect(
                container,
                embeds,
                GuildConfigSlot.INVESTOR_ROLE,
                placeholder="Investor role",
                section=selected,
            )
        )
    elif selected == "roles":
        builder.add_item(
            _ConfigRoleSelect(
                container,
                embeds,
                GuildConfigSlot.ADMIN_ROLE,
                placeholder="Admin role",
                section=selected,
            )
        )
        builder.add_item(
            _ConfigRoleSelect(
                container,
                embeds,
                GuildConfigSlot.SUPPORT_ROLE,
                placeholder="Support role",
                section=selected,
            )
        )
        admin_selected = (
            list(ALL_STAFF_COMMAND_KEYS) if config.admin_commands is None else list(config.admin_commands)
        )
        builder.add_item(
            _ConfigCommandSelect(container, embeds, target="Admin", selected=admin_selected)
        )
        builder.add_item(
            _ConfigCommandSelect(
                container,
                embeds,
                target="Support",
                selected=list(config.support_commands or []),
            )
        )
    elif selected == "wager_ranks":
        builder.add_item(_WagerRankAddSelect(container, embeds))
        if config.wager_ranks:
            builder.add_item(_WagerRankRemoveSelect(container, embeds, config, guild))
        builder.button(
            "Sync ranks",
            style=discord.ButtonStyle.primary,
            callback=_wager_rank_sync_callback(container, embeds),
        )
    elif selected == "support":
        _add_channel(builder, container, embeds, GuildConfigSlot.SUPPORT, "Support panel channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.SUPPORT_CATEGORY, "Ticket category", _CATEGORY, selected)
        builder.add_item(
            _ConfigRoleSelect(
                container,
                embeds,
                GuildConfigSlot.SUPPORT_ROLE,
                placeholder="Support staff role",
                section=selected,
            )
        )
        _add_channel(builder, container, embeds, GuildConfigSlot.SUPPORT_LOGS, "Ticket logs channel", _TEXT, selected)
    elif selected == "alerts":
        _add_channel(builder, container, embeds, GuildConfigSlot.PROVABLY_FAIR, "Provably fair channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.DEPOSIT_ALERTS, "Deposit alerts channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.WITHDRAWAL_ALERTS, "Withdrawal alerts channel", _TEXT, selected)
        _add_channel(builder, container, embeds, GuildConfigSlot.HOUSE_LEDGER, "House ledger channel", _TEXT, selected)
    return builder.build()


def _add_channel(
    builder,
    container: AppContainer,
    embeds: EmbedFactory,
    slot: GuildConfigSlot,
    placeholder: str,
    channel_types: list[discord.ChannelType],
    section: str,
) -> None:
    builder.add_item(
        _ConfigChannelSelect(
            container,
            embeds,
            slot,
            placeholder=placeholder,
            channel_types=channel_types,
            section=section,
        )
    )


def _section_from_page(page: int) -> str:
    return {
        0: "coinflip",
        1: "dice",
        2: "alerts",
        3: "access",
        4: "house",
        5: "support",
        6: "tables",
        7: "race",
    }.get(page, "overview")


def _wager_rank_sync_callback(container: AppContainer, embeds: EmbedFactory):
    async def callback(interaction: discord.Interaction) -> None:
        if not await _guard_config(interaction, container, embeds):
            return
        if not interaction.response.is_done():
            await interaction.response.defer()
        from casino.discord_bot.bot import CasinoBot

        bot = interaction.client
        if isinstance(bot, CasinoBot) and interaction.guild is not None:
            await bot.wager_ranks.sync_guild(interaction.guild)
        config = await container.guild_configs.get(str(interaction.guild_id))
        panel = build_admin_config(container, embeds, config, section="wager_ranks", guild=interaction.guild)
        await interaction.edit_original_response(**panel.edit_kwargs())

    return callback


def _wager_race_prizes_callback(container: AppContainer, embeds: EmbedFactory):
    async def callback(interaction: discord.Interaction) -> None:
        if not await _guard_config(interaction, container, embeds):
            return
        from casino.discord_bot.presentation.modals import WagerRacePrizesModal

        await interaction.response.send_modal(WagerRacePrizesModal(container, embeds, str(interaction.guild_id)))

    return callback


async def _edit_config_panel(
    interaction: discord.Interaction,
    container: AppContainer,
    embeds: EmbedFactory,
    *,
    section: str,
) -> None:
    if not await _guard_config(interaction, container, embeds):
        return
    if not interaction.response.is_done():
        await interaction.response.defer()
    config = await container.guild_configs.get(str(interaction.guild_id))
    panel = build_admin_config(container, embeds, config, section=section, guild=interaction.guild)
    await interaction.edit_original_response(**panel.edit_kwargs())


async def _guard_config(
    interaction: discord.Interaction,
    container: AppContainer,
    embeds: EmbedFactory,
) -> bool:
    if interaction.guild_id is None:
        await _send_config_error(interaction, embeds, "Use this in a server.")
        return False
    try:
        await require_staff_command(interaction, container, "admin:config")
    except PermissionDeniedError as exc:
        await _send_config_error(interaction, embeds, str(exc))
        return False
    return True


async def _send_config_error(
    interaction: discord.Interaction,
    embeds: EmbedFactory,
    message: str,
) -> None:
    panel = embeds.error(message)
    if interaction.response.is_done():
        await interaction.followup.send(**panel.send_kwargs(ephemeral=True))
        return
    await interaction.response.send_message(**panel.send_kwargs(ephemeral=True))
