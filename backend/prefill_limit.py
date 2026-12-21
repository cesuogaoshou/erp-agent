import os

from fastapi import HTTPException
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry


ADMIT = """
local count = tonumber(redis.call('GET', KEYS[1]) or '0')
if count >= tonumber(ARGV[1]) then
    return math.max(1, redis.call('TTL', KEYS[1]))
end
if redis.call('INCR', KEYS[1]) == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return 0
"""


class PrefillLimit:
    def __init__(self, url, limit, window):
        if limit < 1 or window < 1:
            raise ValueError("Prefill rate limit and window must be positive")
        self.client = Redis.from_url(url, socket_connect_timeout=0.5, socket_timeout=0.5,
                                     retry=Retry(NoBackoff(), 0))
        self.limit = limit
        self.window = window

    @classmethod
    def from_environment(cls):
        url = os.getenv("ERP_REDIS_URL")
        if url:
            return cls(url, int(os.getenv("ERP_PREFILL_RATE_LIMIT", "5")),
                       int(os.getenv("ERP_PREFILL_RATE_WINDOW_SECONDS", "60")))
        return None

    def admit(self, actor):
        try:
            wait = self.client.eval(ADMIT, 1, f"erp-agent:prefill:admission:{actor}", self.limit, self.window)
        except RedisError:
            raise HTTPException(503, detail={
                "code": "prefill_rate_unavailable",
                "message": "模型任务限额暂不可用，请稍后重试或使用规则预填。",
            }) from None
        if wait:
            raise HTTPException(429, headers={"Retry-After": str(wait)}, detail={
                "code": "prefill_rate_limited",
                "message": f"模型任务提交频繁，请 {wait} 秒后重试。",
            })
