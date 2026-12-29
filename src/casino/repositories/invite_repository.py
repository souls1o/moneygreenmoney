from __future__ import annotations

import asyncio
from datetime import datetime

from motor.motor_asyncio import AsyncIOMotorClientSession
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from casino.db.mongo import COLLECTION_INVITE_JOINS, COLLECTION_INVITE_LINKS
from casino.domain.invite import InviteJoinRecord, InviteJoinStatus, InviteLinkRecord
from casino.repositories.base import MongoRepository
from casino.repositories.mappers import DocumentMapper


class InviteRepository(MongoRepository):
    def __init__(self, mongo, mapper: DocumentMapper) -> None:
        super().__init__(mongo, COLLECTION_INVITE_LINKS)
        self._mapper = mapper

    @property
    def joins(self):
        return self.database[COLLECTION_INVITE_JOINS]

    async def upsert_link(
        self, link: InviteLinkRecord, session: AsyncIOMotorClientSession | None = None
    ) -> InviteLinkRecord:
        await self.collection.update_one(
            {"guildId": link.guild_id, "userId": link.user_id},
            {"$set": self._mapper.invite_link_to_document(link)},
            upsert=True,
            session=session,
        )
        return link

    async def find_link(
        self, guild_id: str, user_id: str, session: AsyncIOMotorClientSession | None = None
    ) -> InviteLinkRecord | None:
        document = await self.collection.find_one(
            {"guildId": guild_id, "userId": user_id},
            session=session,
        )
        return self._mapper.invite_link_from_document(document) if document else None

    async def find_link_by_code(
        self, code: str, session: AsyncIOMotorClientSession | None = None
    ) -> InviteLinkRecord | None:
        document = await self.collection.find_one({"code": code}, session=session)
        return self._mapper.invite_link_from_document(document) if document else None

    async def insert_join(
        self, join: InviteJoinRecord, session: AsyncIOMotorClientSession | None = None
    ) -> bool:
        try:
            await self.joins.insert_one(self._mapper.invite_join_to_document(join), session=session)
            return True
        except DuplicateKeyError:
            return False

    async def find_join(
        self, guild_id: str, invitee_id: str, session: AsyncIOMotorClientSession | None = None
    ) -> InviteJoinRecord | None:
        document = await self.joins.find_one(
            {"guildId": guild_id, "inviteeId": invitee_id},
            session=session,
        )
        return self._mapper.invite_join_from_document(document) if document else None

    async def replace_join(
        self, join: InviteJoinRecord, session: AsyncIOMotorClientSession | None = None
    ) -> bool:
        result = await self.joins.replace_one(
            {"guildId": join.guild_id, "inviteeId": join.invitee_id, "version": join.version},
            {**self._mapper.invite_join_to_document(join), "version": join.version + 1},
            session=session,
        )
        if result.matched_count == 1:
            join.version += 1
            return True
        return False

    async def claim_payout(
        self,
        guild_id: str,
        invitee_id: str,
        *,
        paid_at: datetime,
        payout_lamports: int,
        payout_usd,
        session: AsyncIOMotorClientSession | None = None,
    ) -> InviteJoinRecord | None:
        document = await self.joins.find_one_and_update(
            {
                "guildId": guild_id,
                "inviteeId": invitee_id,
                "status": InviteJoinStatus.JOINED.value,
                "verifiedAt": {"$ne": None},
            },
            {
                "$set": {
                    "status": InviteJoinStatus.PAID.value,
                    "paidAt": paid_at,
                    "payoutLamports": int(payout_lamports),
                    "payoutUsd": str(payout_usd),
                },
                "$inc": {"version": 1},
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        return self._mapper.invite_join_from_document(document) if document else None

    async def release_payout(
        self,
        guild_id: str,
        invitee_id: str,
        session: AsyncIOMotorClientSession | None = None,
    ) -> None:
        await self.joins.update_one(
            {"guildId": guild_id, "inviteeId": invitee_id, "status": InviteJoinStatus.PAID.value},
            {
                "$set": {
                    "status": InviteJoinStatus.JOINED.value,
                    "paidAt": None,
                    "payoutLamports": 0,
                    "payoutUsd": "0",
                },
                "$inc": {"version": 1},
            },
            session=session,
        )

    async def mark_verified(
        self,
        guild_id: str,
        invitee_id: str,
        verified_at: datetime,
        session: AsyncIOMotorClientSession | None = None,
    ) -> InviteJoinRecord | None:
        document = await self.joins.find_one_and_update(
            {"guildId": guild_id, "inviteeId": invitee_id, "status": InviteJoinStatus.JOINED.value},
            {"$set": {"verifiedAt": verified_at}, "$inc": {"version": 1}},
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        return self._mapper.invite_join_from_document(document) if document else None

    async def list_for_inviter(
        self, guild_id: str, inviter_id: str, session: AsyncIOMotorClientSession | None = None
    ) -> list[InviteJoinRecord]:
        cursor = self.joins.find({"guildId": guild_id, "inviterId": inviter_id}, session=session)
        return [self._mapper.invite_join_from_document(document) async for document in cursor]

    async def list_pending(
        self, guild_id: str, session: AsyncIOMotorClientSession | None = None
    ) -> list[InviteJoinRecord]:
        cursor = self.joins.find(
            {"guildId": guild_id, "status": InviteJoinStatus.JOINED.value},
            session=session,
        )
        return [self._mapper.invite_join_from_document(document) async for document in cursor]

    async def list_paid_since(
        self, since: datetime | None = None, session: AsyncIOMotorClientSession | None = None
    ) -> list[InviteJoinRecord]:
        query: dict = {"status": InviteJoinStatus.PAID.value}
        if since is not None:
            query["paidAt"] = {"$gte": since}
        cursor = self.joins.find(query, session=session)
        joins: list[InviteJoinRecord] = []
        async for document in cursor:
            joins.append(self._mapper.invite_join_from_document(document))
            if len(joins) % 250 == 0:
                await asyncio.sleep(0)
        return joins
