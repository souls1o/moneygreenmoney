from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import httpx

from casino.config.settings import Settings
from casino.db.indexes import IndexInstaller
from casino.db.mongo import MongoDatabase
from casino.db.unit_of_work import UnitOfWorkFactory
from casino.domain.ranks import RankCatalog
from casino.logging.logger import configure_logging, get_logger
from casino.repositories.cursor_repository import CursorRepository
from casino.repositories.game_repository import GameRepository
from casino.repositories.guild_config_repository import GuildConfigRepository
from casino.repositories.house_repository import HouseRepository
from casino.repositories.baccarat_repository import BaccaratRepository
from casino.repositories.jackpot_repository import JackpotRepository
from casino.repositories.ledger_repository import LedgerRepository
from casino.repositories.lock_repository import LockRepository
from casino.repositories.mappers import DocumentMapper
from casino.repositories.rain_repository import RainRepository
from casino.repositories.ticket_repository import TicketRepository
from casino.repositories.rate_limit_repository import RateLimitRepository
from casino.repositories.transaction_repository import TransactionRepository
from casino.repositories.user_repository import UserRepository
from casino.repositories.invite_repository import InviteRepository
from casino.repositories.wager_race_repository import WagerRaceRepository
from casino.services.admin_service import AdminService
from casino.services.affiliate_service import AffiliateService
from casino.services.baccarat_service import BaccaratService
from casino.services.balance_service import BalanceService
from casino.services.custody_service import CustodyService, HouseWalletSyncingUnitOfWorkFactory
from casino.services.deposit_service import DepositService
from casino.services.game_service import GameService
from casino.services.guild_config_service import GuildConfigService
from casino.services.house_stats_service import HouseStatsService
from casino.services.invite_service import InviteService
from casino.services.investor_service import InvestorService
from casino.services.jackpot_service import JackpotService
from casino.services.ledger_service import LedgerService
from casino.services.permission_service import PermissionService
from casino.services.price_service import PriceService
from casino.services.rain_service import RainService
from casino.services.rank_service import RankService
from casino.services.rate_limit_service import RateLimitService
from casino.services.settings_service import SettingsService
from casino.services.ticket_service import TicketService
from casino.services.tip_service import TipService
from casino.services.user_service import UserService
from casino.services.validation_service import ValidationService
from casino.services.verification_service import VerificationService
from casino.services.wager_race_service import WagerRaceService
from casino.services.wager_rank_reward_service import WagerRankRewardService
from casino.services.withdrawal_service import WithdrawalService
from casino.solana_client.addresses import SolanaAddressValidator
from casino.solana_client.deposit_parser import SolanaDepositParser
from casino.solana_client.keys import KeypairLoader, normalize_secret
from casino.solana_client.rpc import SolanaRpcGateway
from casino.solana_client.wallets import DepositWalletDeriver
from casino.utils.clock import SystemClock
from casino.utils.identifiers import IdentifierFactory
from casino.utils.money import MathService
from casino.utils.rng import ProvablyFairService
from casino.utils.text import TextNormalizer
from casino.workers.deposit_stream_worker import DepositStreamWorker
from casino.workers.deposit_worker import DepositMonitorWorker
from casino.workers.expiry_worker import GameExpiryWorker
from casino.workers.locks import DistributedLockService
from casino.workers.jackpot_worker import JackpotWorker
from casino.workers.baccarat_worker import BaccaratWorker
from casino.workers.wager_race_worker import WagerRaceWorker
from casino.workers.rain_worker import RainExpiryWorker
from casino.workers.scheduler import WorkerScheduler


@dataclass(slots=True)
class AppContainer:
    settings: Settings
    mongo: MongoDatabase
    http_client: httpx.AsyncClient
    solana: SolanaRpcGateway
    math: MathService
    price: PriceService
    users: UserService
    balances: BalanceService
    ledger: LedgerService
    affiliates: AffiliateService
    invites: InviteService
    games: GameService
    deposits: DepositService
    withdrawals: WithdrawalService
    validation: ValidationService
    settings_service: SettingsService
    ranks: RankService
    permissions: PermissionService
    rate_limits: RateLimitService
    admin: AdminService
    house_stats: HouseStatsService
    investors: InvestorService
    guild_configs: GuildConfigService
    verification: VerificationService
    rains: RainService
    jackpots: JackpotService
    baccarat: BaccaratService
    wager_races: WagerRaceService
    rank_rewards: WagerRankRewardService
    tickets: TicketService
    tips: TipService
    workers: WorkerScheduler
    deposit_worker: DepositMonitorWorker
    deposit_stream_worker: DepositStreamWorker
    expiry_worker: GameExpiryWorker
    rain_worker: RainExpiryWorker
    jackpot_worker: JackpotWorker
    baccarat_worker: BaccaratWorker
    wager_race_worker: WagerRaceWorker
    house: HouseRepository
    fair: ProvablyFairService
    cursors: CursorRepository
    user_repository: UserRepository

    async def startup(self) -> None:
        logger = get_logger("casino.app")
        await self.mongo.connect()
        await IndexInstaller(self.mongo).install()
        await self.solana.connect()
        await self.price.get_quote(allow_stale=False)
        if self.settings.enable_deposit_monitor and self.solana.is_configured:
            try:
                await self.deposit_worker.tick()
            except Exception:
                get_logger("casino.app").exception("deposit_startup_catchup_failed")
        try:
            await self.deposits.sync_house_wallet()
        except Exception:
            get_logger("casino.app").exception("house_wallet_startup_sync_failed")
        try:
            restored = await self.games.reclaim_unposted_games(grace_seconds=0)
            if restored:
                logger.info("startup_unposted_games_refunded", count=len(restored))
        except Exception:
            logger.exception("startup_unposted_reclaim_failed")
        self.workers.start(
            "game-expiry",
            self.settings.expiry_poll_interval_seconds,
            self.expiry_worker.tick,
        )
        self.workers.start(
            "rain-expiry",
            self.settings.expiry_poll_interval_seconds,
            self.rain_worker.tick,
        )
        self.workers.start(
            "jackpot",
            self.settings.expiry_poll_interval_seconds,
            self.jackpot_worker.tick,
        )
        self.workers.start(
            "baccarat",
            self.settings.expiry_poll_interval_seconds,
            self.baccarat_worker.tick,
        )
        self.workers.start(
            "wager-race",
            self.settings.expiry_poll_interval_seconds,
            self.wager_race_worker.tick,
        )
        if self.settings.enable_deposit_monitor and self.solana.is_configured:
            self.workers.start(
                "deposit-monitor",
                self.settings.deposit_poll_interval_seconds,
                self.deposit_worker.tick,
            )
            if self.settings.enable_deposit_stream:
                self.workers.start_background("deposit-stream", self.deposit_stream_worker.run)
        logger.info(
            "application_started",
            environment=self.settings.environment,
            solanaWallet=self.solana.is_configured,
        )

    async def shutdown(self) -> None:
        logger = get_logger("casino.app")
        await self.workers.stop()
        await self.http_client.aclose()
        await self.solana.close()
        await self.mongo.close()
        logger.info("application_stopped")


class ContainerFactory:
    def build(self, settings: Settings) -> AppContainer:
        configure_logging(settings)
        clock = SystemClock()
        identifiers = IdentifierFactory()
        math = MathService(settings.house_fee_bps)
        mongo = MongoDatabase(settings)
        mapper = DocumentMapper()
        http_client = httpx.AsyncClient(headers={"Accept": "application/json"})
        solana = SolanaRpcGateway(settings, KeypairLoader())
        uow = UnitOfWorkFactory(mongo)
        deposit_wallets = None
        if settings.deposit_master_secret is not None:
            deposit_wallets = DepositWalletDeriver(
                normalize_secret(settings.deposit_master_secret.get_secret_value())
            )

        users_repo = UserRepository(mongo, mapper)
        games_repo = GameRepository(mongo, mapper)
        tx_repo = TransactionRepository(mongo, mapper)
        ledger_repo = LedgerRepository(mongo, mapper)
        house_repo = HouseRepository(mongo, mapper)
        guild_config_repo = GuildConfigRepository(mongo, mapper)
        cursor_repo = CursorRepository(mongo, mapper)
        lock_repo = LockRepository(mongo)
        rate_repo = RateLimitRepository(mongo)
        jackpots_repo = JackpotRepository(mongo, mapper)

        baccarat_repo = BaccaratRepository(mongo, mapper)
        custody = CustodyService(solana, house_repo)
        uow = HouseWalletSyncingUnitOfWorkFactory(uow, custody)

        ledger = LedgerService(ledger_repo, identifiers, clock)
        balances = BalanceService(users_repo, tx_repo, house_repo, ledger, identifiers, clock)
        fair = ProvablyFairService()
        users = UserService(users_repo, identifiers, clock, settings, deposit_wallets, fair)
        price = PriceService(settings, clock, http_client)
        validation = ValidationService(
            math,
            Decimal(settings.min_bet_usd),
            settings.currency_codes(),
            Decimal(settings.min_invest_usd),
            Decimal(settings.max_invest_usd),
        )
        affiliates = AffiliateService(users_repo, users, balances, clock)
        invites_repo = InviteRepository(mongo, mapper)
        invites = InviteService(
            invites_repo,
            users,
            balances,
            price,
            math,
            clock,
            uow,
            reward_usd=Decimal(settings.invite_reward_usd),
            enabled=settings.enable_invite_event,
        )
        games = GameService(
            games_repo,
            users_repo,
            users,
            balances,
            price,
            validation,
            math,
            fair,
            identifiers,
            clock,
            uow,
            settings,
            house_repo,
            affiliates,
            jackpot_repository=jackpots_repo,
            baccarat_repository=baccarat_repo,
        )
        guild_configs = GuildConfigService(guild_config_repo, clock)
        wager_races_repo = WagerRaceRepository(mongo, mapper)
        wager_races = WagerRaceService(
            wager_races_repo,
            guild_configs,
            balances,
            house_repo,
            price,
            clock,
            uow,
        )
        games._wager_races = wager_races
        rank_rewards = WagerRankRewardService(
            users,
            users_repo,
            guild_configs,
            balances,
            price,
            math,
            clock,
            uow,
        )
        verification = VerificationService(clock)
        house_stats = HouseStatsService(
            games_repo,
            house_repo,
            price,
            clock,
            solana,
            jackpot_repository=jackpots_repo,
            transaction_repository=tx_repo,
            baccarat_repository=baccarat_repo,
            wager_race_repository=wager_races_repo,
            invite_repository=invites_repo,
        )
        investors = InvestorService(
            users,
            users_repo,
            balances,
            house_repo,
            price,
            validation,
            math,
            clock,
            uow,
            settings,
            house_stats,
        )
        deposits = DepositService(
            users,
            balances,
            price,
            tx_repo,
            solana,
            SolanaDepositParser(),
            uow,
            TextNormalizer(),
            house_repo,
            investors,
            custody,
        )
        address_validator = SolanaAddressValidator()
        settings_service = SettingsService(users, validation, address_validator, settings)
        ranks = RankService(RankCatalog())
        admin = AdminService(
            users,
            balances,
            games,
            house_repo,
            price,
            uow,
            solana,
            address_validator,
            tx_repo,
            investors,
        )
        lock_service = DistributedLockService(lock_repo, clock, identifiers)
        workers = WorkerScheduler(lock_service)
        deposit_worker = DepositMonitorWorker(deposits, solana, cursor_repo, clock, settings)
        deposit_stream_worker = DepositStreamWorker(deposits, settings)
        users.set_on_deposit_wallet(deposit_stream_worker.request_sync)
        expiry_worker = GameExpiryWorker(games)
        rains_repo = RainRepository(mongo, mapper)
        rains = RainService(
            rains_repo,
            users,
            balances,
            price,
            validation,
            math,
            fair,
            identifiers,
            clock,
            uow,
            settings,
            house_repo,
            games_repo,
            tx_repo,
        )
        rain_worker = RainExpiryWorker(rains)
        jackpots = JackpotService(
            jackpots_repo,
            users,
            users_repo,
            balances,
            price,
            validation,
            math,
            fair,
            identifiers,
            clock,
            uow,
            settings,
            house_repo,
            wager_races=wager_races,
        )
        jackpot_worker = JackpotWorker(jackpots)
        baccarat = BaccaratService(
            baccarat_repo,
            users,
            users_repo,
            balances,
            price,
            validation,
            math,
            fair,
            identifiers,
            clock,
            uow,
            settings,
            house_repo,
            wager_races=wager_races,
            affiliates=affiliates,
        )
        baccarat_worker = BaccaratWorker(baccarat)
        wager_race_worker = WagerRaceWorker(wager_races)
        tickets = TicketService(
            TicketRepository(mongo, mapper),
            guild_configs,
            identifiers,
            clock,
        )
        tips = TipService(users, balances, price, uow)

        return AppContainer(
            settings=settings,
            mongo=mongo,
            http_client=http_client,
            solana=solana,
            math=math,
            price=price,
            users=users,
            balances=balances,
            ledger=ledger,
            affiliates=affiliates,
            invites=invites,
            games=games,
            deposits=deposits,
            withdrawals=WithdrawalService(
                settings,
                users,
                address_validator,
                balances,
                ledger,
                price,
                solana,
                tx_repo,
                uow,
            ),
            validation=validation,
            settings_service=settings_service,
            ranks=ranks,
            permissions=PermissionService(settings),
            rate_limits=RateLimitService(rate_repo, clock, settings),
            admin=admin,
            house_stats=house_stats,
            investors=investors,
            guild_configs=guild_configs,
            verification=verification,
            rains=rains,
            jackpots=jackpots,
            baccarat=baccarat,
            wager_races=wager_races,
            rank_rewards=rank_rewards,
            tickets=tickets,
            tips=tips,
            workers=workers,
            deposit_worker=deposit_worker,
            deposit_stream_worker=deposit_stream_worker,
            expiry_worker=expiry_worker,
            rain_worker=rain_worker,
            jackpot_worker=jackpot_worker,
            baccarat_worker=baccarat_worker,
            wager_race_worker=wager_race_worker,
            house=house_repo,
            fair=fair,
            cursors=cursor_repo,
            user_repository=users_repo,
        )
