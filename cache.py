"""
GreenScope — Emission Factor Cache
Redis-backed cache for emission factors.
Avoids redundant API calls. TTL = 24h by default.

Cache key format: ef:{activity_type}:{region}:{year}
"""

import json
import hashlib
import structlog
from typing import Optional
from redis.asyncio import Redis

from calculation_engine.models.schemas import EmissionFactor

log = structlog.get_logger()

DEFAULT_TTL = 86400  # 24 hours


class EmissionFactorCache:

    def __init__(self, redis: Redis, ttl: int = DEFAULT_TTL):
        self.redis = redis
        self.ttl = ttl

    def _make_key(self, activity_type: str, region: str, year: Optional[int]) -> str:
        raw = f"ef:{activity_type}:{region}:{year or 'latest'}"
        return hashlib.md5(raw.encode()).hexdigest()

    async def get(
        self,
        activity_type: str,
        region: str,
        year: Optional[int] = None,
    ) -> Optional[EmissionFactor]:
        key = self._make_key(activity_type, region, year)
        try:
            raw = await self.redis.get(key)
            if raw:
                log.debug("cache_hit", key=key, activity_type=activity_type)
                return EmissionFactor(**json.loads(raw))
            log.debug("cache_miss", key=key, activity_type=activity_type)
            return None
        except Exception as e:
            log.warning("cache_get_error", error=str(e))
            return None

    async def set(
        self,
        activity_type: str,
        region: str,
        year: Optional[int],
        factor: EmissionFactor,
    ) -> None:
        key = self._make_key(activity_type, region, year)
        try:
            await self.redis.setex(
                key,
                self.ttl,
                factor.model_dump_json(),
            )
            log.debug("cache_set", key=key, activity_type=activity_type, ttl=self.ttl)
        except Exception as e:
            log.warning("cache_set_error", error=str(e))

    async def invalidate(self, activity_type: str, region: str, year: Optional[int] = None) -> None:
        key = self._make_key(activity_type, region, year)
        await self.redis.delete(key)

    async def health_check(self) -> bool:
        try:
            await self.redis.ping()
            return True
        except Exception:
            return False
