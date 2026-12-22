"""Event-driven background catalog discovery."""
import asyncio
import logging


async def refresh_loop(registry, *, interval=5):
    """Consume pending refresh requests; ordinary failures do not stop the loop.

    Taking a request clears its flag. A failed/interrupted consumed request is
    not replayed; discovery also clears the flag on reconciliation or health
    recording, as before. Operators may explicitly request another refresh.
    """
    while True:
        await asyncio.sleep(interval)
        try:
            pending = await asyncio.to_thread(registry.take_refresh_requests)
            if pending:
                await registry.refresh(pending)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Background discovery cycle failed (%s)", type(exc).__name__)
