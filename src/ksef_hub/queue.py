"""arq job queue: connection and the jobs the web layer enqueues."""

import time
from functools import lru_cache

from arq import ArqRedis, create_pool
from arq.connections import RedisSettings

from ksef_hub.config import get_settings


@lru_cache
def redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(get_settings().redis_url)


async def connect() -> ArqRedis:
    return await create_pool(redis_settings())


async def enqueue_extraction(pool: ArqRedis, invoice_id: int) -> None:
    await pool.enqueue_job("extract_invoice", invoice_id, _job_id=f"extract:{invoice_id}")


async def enqueue_send(pool: ArqRedis, invoice_id: int, job_id: str) -> None:
    # The job id is unique per invoice and XML: enqueuing twice keeps a single job.
    await pool.enqueue_job("send_invoice", invoice_id, _job_id=job_id)


async def enqueue_poll(
    pool: ArqRedis, invoice_id: int, attempt: int, delay: float, send_attempt: int = 0
) -> None:
    await pool.enqueue_job(
        "poll_invoice",
        invoice_id,
        attempt,
        send_attempt,
        _job_id=f"poll:{invoice_id}:{send_attempt}:{attempt}",
        _defer_by=delay,
    )


async def enqueue_purchase_sync(pool: ArqRedis, user_id: int) -> None:
    # At most one sync per user per minute, however often the button is clicked.
    bucket = int(time.time() // 60)
    await pool.enqueue_job("sync_purchases", user_id, _job_id=f"sync:{user_id}:{bucket}")
