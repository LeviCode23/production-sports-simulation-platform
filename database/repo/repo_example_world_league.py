# infrastructure/database/repo/world_league.py
#
# Repository for the World League leaderboard system.
# Implements a dual-storage pattern: PostgreSQL as the source of truth,
# Redis sorted sets for O(log N) ranking queries and cached top-N results.
#
# NOTE: Redis key names have been replaced with placeholders.
# The real keys follow a similar naming convention.

import json
from datetime import timedelta
from typing import Union

from sqlalchemy import select, delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from infrastructure.database.models import WorldLeague
from infrastructure.database.repo.base import BaseRepo
from infrastructure.redis.factory import RedisFactory

import logging
logger = logging.getLogger(__name__)

SessionLike = Union[AsyncSession, async_sessionmaker]


class WorldLeagueRepo(BaseRepo):
    """
    Manages leaderboard data across PostgreSQL and Redis.

    Redis sorted sets (ZSET) provide O(log N) ranking lookups.
    Cached top-10 results are stored as JSON strings with TTL
    to avoid rebuilding on every request.

    PostgreSQL remains the single source of truth; Redis is
    populated on demand and resynced if found empty.
    """

    # Cached JSON top-10 per category (TTL-based invalidation)
    CACHED_TOP_POINTS = "lb:cache:points"
    CACHED_TOP_GOALS = "lb:cache:goals"
    CACHED_TOP_CLEANSHEETS = "lb:cache:cs"

    # Sorted sets for real-time ranking
    ZSET_POINTS = "lb:zset:points"
    ZSET_GOALS = "lb:zset:goals"
    ZSET_CLEANSHEETS = "lb:zset:cs"

    def __init__(self, session_or_pool: SessionLike, redis_factory: RedisFactory):
        super().__init__(session_or_pool)
        self.redis = redis_factory.get("ETC")

    # ──────────────────────────────────────────────
    # Write operations
    # ──────────────────────────────────────────────

    async def add_points(self, user_id: int, points: int):
        """
        Atomically increment a user's league points.

        Uses PostgreSQL upsert (INSERT ... ON CONFLICT DO UPDATE) to avoid
        race conditions, then mirrors the change into the Redis sorted set
        and invalidates the cached top-10 so the next read rebuilds it.
        """
        stmt = insert(WorldLeague).values(
            user_id=user_id,
            points=points
        ).on_conflict_do_update(
            index_elements=[WorldLeague.user_id],
            set_={"points": WorldLeague.points + points}
        )
        async with self.get_session() as session:
            await session.execute(stmt)
            await session.commit()

        await self.redis.zincrby(self.ZSET_POINTS, points, str(user_id))
        await self.redis.delete(self.CACHED_TOP_POINTS)

    async def add_match_stats(self, user_id: int, scored: int, conceded: int, clean_sheet: bool):
        """
        Record post-match statistics (goals scored/conceded, clean sheet).

        Same dual-write approach: upsert into PostgreSQL, then update
        the corresponding Redis sorted sets and invalidate caches.
        """
        logger.info(
            "Adding match stats for user %s: scored=%s, conceded=%s, clean_sheet=%s",
            user_id, scored, conceded, clean_sheet
        )
        stmt = insert(WorldLeague).values(
            user_id=user_id,
            goals_scored=scored,
            goals_conceded=conceded,
            clean_sheets=1 if clean_sheet else 0
        ).on_conflict_do_update(
            index_elements=[WorldLeague.user_id],
            set_={
                "goals_scored": WorldLeague.goals_scored + scored,
                "goals_conceded": WorldLeague.goals_conceded + conceded,
                "clean_sheets": WorldLeague.clean_sheets + (1 if clean_sheet else 0),
            }
        )
        async with self.get_session() as session:
            await session.execute(stmt)
            await session.commit()

        await self.redis.zincrby(self.ZSET_GOALS, scored, str(user_id))
        await self.redis.zincrby(self.ZSET_CLEANSHEETS, int(clean_sheet), str(user_id))
        await self.redis.delete(self.CACHED_TOP_GOALS)
        await self.redis.delete(self.CACHED_TOP_CLEANSHEETS)

    # ──────────────────────────────────────────────
    # Read operations — cached leaderboards
    # ──────────────────────────────────────────────

    async def get_cached_top10_points(self) -> list[dict]:
        """Return cached top-10 by points, rebuild on cache miss."""
        cached = await self.redis.get(self.CACHED_TOP_POINTS)
        if cached:
            try:
                return json.loads(cached)
            except Exception:
                pass
        return await self.build_and_cache_top10(self.ZSET_POINTS, self.CACHED_TOP_POINTS)

    async def get_cached_top10_goals(self) -> list[dict]:
        """Return cached top-10 by goals scored, rebuild on cache miss."""
        cached = await self.redis.get(self.CACHED_TOP_GOALS)
        if cached:
            try:
                return json.loads(cached)
            except Exception:
                pass
        return await self.build_and_cache_top10(self.ZSET_GOALS, self.CACHED_TOP_GOALS)

    async def get_cached_top10_cleansheets(self) -> list[dict]:
        """Return cached top-10 by clean sheets, rebuild on cache miss."""
        cached = await self.redis.get(self.CACHED_TOP_CLEANSHEETS)
        if cached:
            try:
                return json.loads(cached)
            except Exception:
                pass
        return await self.build_and_cache_top10(self.ZSET_CLEANSHEETS, self.CACHED_TOP_CLEANSHEETS)

    async def build_and_cache_top10(self, zset_key: str, cache_key: str) -> list[dict]:
        """
        Build the top-10 leaderboard from the Redis sorted set,
        enrich each entry with full model data from PostgreSQL,
        and cache the result as JSON with a 10-minute TTL.

        If the sorted set is empty (e.g. after Redis restart),
        triggers a full resync from PostgreSQL before retrying.
        """
        top_raw = await self.redis.zrevrange(zset_key, 0, 9, withscores=True)

        if not top_raw:
            logger.warning("[LEADERBOARD] ZSET %s is empty — resyncing from PostgreSQL", zset_key)
            await self.resync_full_leaderboard()
            top_raw = await self.redis.zrevrange(zset_key, 0, 9, withscores=True)

        user_ids: list[int] = []
        for uid, _ in top_raw:
            if isinstance(uid, (bytes, bytearray)):
                uid = uid.decode()
            user_ids.append(int(uid))

        if not user_ids:
            await self.redis.setex(cache_key, timedelta(minutes=10), json.dumps([]))
            return []

        # Fetch full model data from PostgreSQL to enrich the response
        async with self.get_session() as session:
            result = await session.execute(
                select(WorldLeague).where(WorldLeague.user_id.in_(user_ids))
            )
            entries = result.scalars().all()

        by_id = {e.user_id: e for e in entries}

        ordered: list[dict] = []
        for uid, score in top_raw:
            if isinstance(uid, (bytes, bytearray)):
                uid = uid.decode()
            uid = int(uid)
            entry = by_id.get(uid)
            if not entry:
                continue
            d = entry.as_dict() if hasattr(entry, "as_dict") else {
                "user_id": entry.user_id,
                "points": entry.points,
                "goals_scored": entry.goals_scored,
                "goals_conceded": entry.goals_conceded,
                "clean_sheets": entry.clean_sheets,
            }
            d["score"] = int(score)
            ordered.append(d)

        await self.redis.setex(cache_key, timedelta(minutes=10), json.dumps(ordered))
        return ordered

    # ──────────────────────────────────────────────
    # Read operations — individual rank
    # ──────────────────────────────────────────────

    async def get_points_rank(self, user_id: int) -> int | None:
        """
        Return the user's 1-based rank by points.

        Tries the Redis sorted set first. If the user is missing
        (new player or cache eviction), syncs from PostgreSQL and retries.
        Returns None if the user has no league entry at all.
        """
        rank = await self.redis.zrevrank(self.ZSET_POINTS, str(user_id))
        if rank is not None:
            return int(rank) + 1
        await self.sync_score_from_pg(user_id)
        rank = await self.redis.zrevrank(self.ZSET_POINTS, str(user_id))
        return int(rank) + 1 if rank is not None else None

    async def get_goals_rank(self, user_id: int) -> int | None:
        """Return the user's 1-based rank by goals scored, or None."""
        rank = await self.redis.zrevrank(self.ZSET_GOALS, str(user_id))
        return int(rank) + 1 if rank is not None else None

    async def get_clean_sheets_rank(self, user_id: int) -> int | None:
        """Return the user's 1-based rank by clean sheets, or None."""
        rank = await self.redis.zrevrank(self.ZSET_CLEANSHEETS, str(user_id))
        return int(rank) + 1 if rank is not None else None

    # ──────────────────────────────────────────────
    # Sync & recovery
    # ──────────────────────────────────────────────

    async def sync_score_from_pg(self, user_id: int):
        """
        Load a single user's league data from PostgreSQL and populate
        all Redis sorted sets. Used as a fallback when the user is
        missing from Redis (e.g. first query or after cache eviction).
        """
        async with self.get_session() as session:
            result = await session.execute(
                select(WorldLeague).where(WorldLeague.user_id == user_id)
            )
            entry = result.scalar_one_or_none()
            if not entry:
                return

        await self.redis.zadd(self.ZSET_POINTS, {str(user_id): int(entry.points or 0)})
        await self.redis.zadd(self.ZSET_GOALS, {str(user_id): int(entry.goals_scored or 0)})
        await self.redis.zadd(self.ZSET_CLEANSHEETS, {str(user_id): int(entry.clean_sheets or 0)})

    async def resync_full_leaderboard(self):
        """
        Full rebuild: clear all Redis sorted sets and repopulate them
        from PostgreSQL. Called automatically when a sorted set is found
        empty (e.g. after Redis restart or data loss).
        """
        await self.redis.delete(self.ZSET_POINTS)
        await self.redis.delete(self.ZSET_GOALS)
        await self.redis.delete(self.ZSET_CLEANSHEETS)

        async with self.get_session() as session:
            result = await session.execute(select(WorldLeague))
            entries = result.scalars().all()

        points = {str(e.user_id): int(e.points or 0) for e in entries}
        goals = {str(e.user_id): int(e.goals_scored or 0) for e in entries}
        cleans = {str(e.user_id): int(e.clean_sheets or 0) for e in entries}

        if points:
            await self.redis.zadd(self.ZSET_POINTS, points)
        if goals:
            await self.redis.zadd(self.ZSET_GOALS, goals)
        if cleans:
            await self.redis.zadd(self.ZSET_CLEANSHEETS, cleans)

    # ──────────────────────────────────────────────
    # Admin / season reset
    # ──────────────────────────────────────────────

    async def reset_full_leaderboard(self):
        """
        Complete season reset: wipe all Redis keys and truncate
        the PostgreSQL table. Intended for end-of-season use only.
        """
        try:
            await self.redis.delete(self.ZSET_POINTS, self.ZSET_GOALS, self.ZSET_CLEANSHEETS)
            await self.redis.delete(self.CACHED_TOP_POINTS, self.CACHED_TOP_GOALS, self.CACHED_TOP_CLEANSHEETS)

            async with self.get_session() as session:
                await session.execute(delete(WorldLeague))
                await session.commit()
        except Exception as e:
            logger.exception("[LEADERBOARD RESET] Failed: %s", e)
            raise

    async def reset_user_from_leaderboard(self, user_id: int) -> bool:
        """
        Remove a single user from the leaderboard (both Redis and PostgreSQL).
        Used by admin tools for manual corrections.
        """
        await self.redis.zrem(self.ZSET_POINTS, str(user_id))
        await self.redis.zrem(self.ZSET_GOALS, str(user_id))
        await self.redis.zrem(self.ZSET_CLEANSHEETS, str(user_id))

        async with self.get_session() as session:
            await session.execute(delete(WorldLeague).where(WorldLeague.user_id == user_id))
            await session.commit()
        return True
