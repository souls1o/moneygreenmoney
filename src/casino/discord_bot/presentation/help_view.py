from __future__ import annotations

from dataclasses import dataclass

import discord

from casino.container import AppContainer
from casino.discord_bot.presentation.builder import CasinoPanel
from casino.discord_bot.presentation.embeds import EmbedFactory
from casino.discord_bot.presentation.ids import ComponentIdCodec


@dataclass(frozen=True, slots=True)
class HelpCategory:
    value: str
    label: str
    description: str


HELP_CATEGORIES: tuple[HelpCategory, ...] = (
    HelpCategory("overview", "Overview", "Start here"),
    HelpCategory("wallet", "Wallet", "Balance, deposits, tips, settings"),
    HelpCategory("pvp", "Player vs player", "Coinflip, dice, target"),
    HelpCategory("house", "House games", "Games against the house"),
    HelpCategory("social", "Social", "Profile, rain, invites, weekly race, affiliate, invest"),
    HelpCategory("admin", "Admin", "Staff commands"),
)


def help_categories(*, admin: bool) -> tuple[HelpCategory, ...]:
    if admin:
        return HELP_CATEGORIES
    return tuple(category for category in HELP_CATEGORIES if category.value != "admin")


def build_help_panel(
    embeds: EmbedFactory,
    *,
    owner_id: str,
    category: str = "overview",
    admin: bool = False,
) -> CasinoPanel:
    categories = help_categories(admin=admin)
    selected = category if any(item.value == category for item in categories) else "overview"
    title, body = _help_body(embeds, selected, admin=admin)
    builder = (
        embeds.builder(title, description=body)
        .persistent()
        .add_item(HelpCategorySelect(owner_id=owner_id, current=selected, admin=admin))
    )
    return builder.build()


def can_see_admin_help(interaction: discord.Interaction, container: AppContainer) -> bool:
    member = interaction.user
    role_ids = [role.id for role in member.roles] if isinstance(member, discord.Member) else []
    if isinstance(member, discord.Member) and member.guild_permissions.administrator:
        return True
    return container.permissions.can_view_house_stats(member.id, role_ids)


class HelpCategorySelect(discord.ui.Select):
    def __init__(
        self,
        *,
        owner_id: str,
        current: str,
        admin: bool,
    ) -> None:
        options = [
            discord.SelectOption(
                label=category.label,
                value=category.value,
                description=category.description,
                default=category.value == current,
            )
            for category in help_categories(admin=admin)
        ]
        super().__init__(
            custom_id=ComponentIdCodec().help_category(owner_id),
            placeholder="Choose a command category",
            min_values=1,
            max_values=1,
            options=options,
        )


def _help_body(embeds: EmbedFactory, category: str, *, admin: bool) -> tuple[str, str]:
    from decimal import Decimal

    fee = embeds._container.settings.house_fee_rate_display
    min_bet = embeds._container.math.format_fiat_symbol(
        Decimal(str(embeds._container.settings.min_bet_usd)),
        "USD",
    )
    if category == "wallet":
        return (
            "Help · Wallet",
            (
                "`/balance` — show your SOL balance, deposit address, and withdraw.\n"
                "`/housebal` — show how much SOL is in the house book.\n"
                "`/tip <member> <amount>` — send SOL from your balance to another player.\n"
                "`/settings` — set your betting currency, client seed, and wallet.\n\n"
                "Deposits and withdrawals credit in full. Amounts use your `/settings` currency."
            ),
        )
    if category == "pvp":
        return (
            "Help · Player vs player",
            (
                "`/coinflip <amount>` — open a private rules panel. Set **1v1 or 2v2**, Heads/Tails, "
                "and first-to, then **Create table**. Join from the listing, then every seated player presses **Ready**.\n"
                "`/dice <amount>` — open a private rules panel. Set matchup and first-to, then **Create table**. "
                "Highest two-dice total scores the point. In **2v2** that point goes to the team.\n"
                "`/roll` — roll 2 dice on your turn in the active dice table.\n"
                "`/target <amount>` — open a table in the channel you used. Set **1v1 / 1v1v1 / 1v1v1v1**, "
                "then **Create table**. Players lock a number from 1–999. Closest to the draw wins.\n\n"
                f"PvP games take **{fee} of the total pot** when they resolve. "
                f"Minimum bet is **{min_bet}**. There is no player vs player max."
            ),
        )
    if category == "house":
        return (
            "Help · House games",
            (
                "`/blackjack <amount>` — deal vs the house. Blackjack pays 3:2. No extra 3% game fee.\n"
                "`/baccarat <amount>` — punto banco vs the house. Player 1:1, Banker 0.95:1, Tie 8:1.\n"
                "`/limbo <amount> <multiplier>` — win if the crash is at least your target. Odds include a 3% edge.\n"
                "`/mines <amount>` — pick 1–24 mines, open gems, then cash out. 3% edge in the odds.\n"
                "`/tower <amount> <difficulty>` — climb floors. Easy 4 tiles, Medium 3, Hard 2.\n"
                "`/rocket <amount> <difficulty>` — ride stages. Easy, Medium, Hard, or Expert.\n"
                "`/hilo <amount>` — guess higher or lower. One option also wins on a tie.\n"
                "`/videopoker <amount>` — Jacks or Better. Hold cards, then Draw. Open **Paytable** for the pays.\n\n"
                "Baccarat also has a persistent table in the configured channel. "
                "House games max bet is **10% of the house book**."
            ),
        )
    if category == "social":
        return (
            "Help · Social",
            (
                "`/help` — this command list.\n"
                "`/profile [member]` — casino stats and game history.\n"
                "`/affiliate [member]` — view affiliate stats, or lock a referrer. The lock cannot be changed. "
                "House-game bets pay a cut of expected edge. Blackjack and video poker also pay for that hand's mistakes.\n"
                "`/invites` — valid invites and invite payouts. Share your own Discord invite; joins through it count after verification.\n"
                "`/weekly` — your place in the weekly wager race, with 2 spots ahead and 2 spots behind.\n"
                "`/rain <amount> <duration>` — start a rain. Joiners need 10% wager and deposit after it starts, "
                "plus the required status.\n\n"
                "Support tickets open from the persistent support panel."
            ),
        )
    if category == "admin":
        return (
            "Help · Admin",
            (
                "`/admin credit` · `/admin debit` — adjust a player's SOL.\n"
                "`/admin cancel` — force-cancel an open coinflip.\n"
                "`/admin expire` — auto-flip full tables that have waited an hour.\n"
                "`/admin remove-weekly <member>` — remove a player from the current weekly race leaderboard.\n"
                "`/admin fix-invites <inviter> <members>` — paste everyone Discord shows as joined by that inviter. Missing verified invites are credited.\n"
                "`/admin house` — show house treasury.\n"
                "`/admin fund-house` — add SOL to house reserves.\n"
                "`/admin config` — set lobby, outcomes, roles, PF, and alert channels.\n"
                "`/admin post` — send casino embeds to a channel.\n"
                "`/admin grant-role` — grant founder or moderator.\n"
                "`/check_balance` — inspect a member's casino balance.\n"
                "`/credit_deposit` — credit a deposit that was not applied.\n"
                "`/complete_withdrawal` — finish a withdrawal that was debited.\n"
                "`/housestats` — house book, super wallet, and timeframe stats.\n"
                "`/reset_housestats` — reset house stats windows and lifetime fees.\n"
                "`/clear_housebal` — set the house book SOL balance to zero.\n"
                "`/admin_rain` — start a rain with custom wager and deposit requirements."
            ),
        )
    return (
        "Help",
        (
            "PvP casino on Solana. Bets use your in-bot SOL balance.\n\n"
            "Choose a category from the dropdown to see those commands.\n"
            "• **Wallet** — balance, deposits, tips, settings\n"
            "• **Player vs player** — coinflip, dice, target\n"
            "• **House games** — blackjack, baccarat, limbo, mines, tower, rocket, hi-lo, video poker\n"
            "• **Social** — profile, rain, invites, weekly race, affiliate, invest\n"
            + ("• **Admin** — staff commands\n" if admin else "")
            + f"\nMinimum bet is **{min_bet}**. Use `/balance` to deposit, then pick a game."
        ),
    )
