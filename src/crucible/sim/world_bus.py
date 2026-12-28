from __future__ import annotations

import asyncio
from collections import deque
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from crucible.sim.schemas import WorldEvent, WorldEventStatus

BackpressurePolicy = Literal["block", "drop_newest", "drop_oldest"]

DEFAULT_BROADCAST_EVENTS: frozenset[str] = frozenset(
    {
        "event_available",
        "show_published",
        "store_opened",
        "catalog_updated",
    }
)


class WorldBusStats(BaseModel):
    """Observable metrics for WorldBus delivery, lifecycle, and backpressure."""

    published_count: int = 0
    delivered_count: int = 0
    processed_count: int = 0
    dropped_count: int = 0
    expired_count: int = 0
    max_queue_size: int = 256
    queue_depths: dict[str, int] = Field(default_factory=dict)
    broadcast_depths: dict[str, int] = Field(default_factory=dict)


class _BroadcastChannel:
    """Bounded 1-to-many announcement channel with per-consumer cursors."""

    def __init__(self, maxsize: int) -> None:
        self.maxsize = max(1, maxsize)
        self.events: deque[tuple[int, WorldEvent]] = deque()
        self.next_seq: int = 0
        self.condition = asyncio.Condition()
        self.cursors: dict[str, int] = {}

    async def publish(
        self,
        event: WorldEvent,
        *,
        policy: BackpressurePolicy,
    ) -> tuple[bool, WorldEvent | None]:
        dropped_old: WorldEvent | None = None
        async with self.condition:
            if len(self.events) >= self.maxsize:
                if policy == "drop_newest":
                    return False, None
                # Broadcast channels cannot block indefinitely without a fixed subscriber set;
                # evict oldest entry to keep memory strictly bounded.
                _, dropped_old = self.events.popleft()
            self.events.append((self.next_seq, event))
            self.next_seq += 1
            self.condition.notify_all()
        return True, dropped_old

    async def consume(
        self,
        consumer_id: str,
        *,
        timeout: float,
        closed_flag: list[bool],
    ) -> WorldEvent | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)

        async with self.condition:
            cursor = self.cursors.get(consumer_id, 0)
            while True:
                for seq, ev in self.events:
                    if seq >= cursor:
                        self.cursors[consumer_id] = seq + 1
                        return ev

                if closed_flag[0]:
                    return None

                remaining = deadline - loop.time()
                if remaining <= 0:
                    return None
                try:
                    await asyncio.wait_for(self.condition.wait(), timeout=remaining)
                except TimeoutError:
                    return None

    async def notify_close(self) -> None:
        async with self.condition:
            self.condition.notify_all()


class WorldBus:
    """Typed, bounded async pub/sub bus coordinating cross-role simulation handoffs.

    Coordinates actors without duplicating target application business logic.
    Supports both competing-consumer work queues (e.g. `order_placed`, `order_ready`)
    and 1-to-many broadcast announcements (e.g. `event_available`, `store_opened`).
    """

    def __init__(
        self,
        *,
        run_id: str,
        max_queue_size: int = 256,
        backpressure_policy: BackpressurePolicy = "block",
        publish_timeout_seconds: float = 2.0,
        broadcast_event_types: set[str] | frozenset[str] | None = None,
        history_limit: int = 1000,
    ) -> None:
        if max_queue_size < 1:
            raise ValueError("max_queue_size must be >= 1")
        self.run_id = run_id
        self.max_queue_size = max_queue_size
        self.backpressure_policy: BackpressurePolicy = backpressure_policy
        self.publish_timeout_seconds = publish_timeout_seconds
        self.broadcast_event_types: set[str] = set(
            DEFAULT_BROADCAST_EVENTS if broadcast_event_types is None else broadcast_event_types
        )

        self._work_queues: dict[str, asyncio.Queue[WorldEvent]] = {}
        self._broadcasts: dict[str, _BroadcastChannel] = {}
        self._history: deque[WorldEvent] = deque(maxlen=max(1, history_limit))
        self._closed: list[bool] = [False]

        self._published_count = 0
        self._delivered_count = 0
        self._processed_count = 0
        self._dropped_count = 0
        self._expired_count = 0

    def register_broadcast_channel(self, event_type: str) -> None:
        self.broadcast_event_types.add(event_type)

    def _get_work_queue(self, event_type: str) -> asyncio.Queue[WorldEvent]:
        queue = self._work_queues.get(event_type)
        if queue is None:
            queue = asyncio.Queue(maxsize=self.max_queue_size)
            self._work_queues[event_type] = queue
        return queue

    def _get_broadcast_channel(self, event_type: str) -> _BroadcastChannel:
        channel = self._broadcasts.get(event_type)
        if channel is None:
            channel = _BroadcastChannel(maxsize=self.max_queue_size)
            self._broadcasts[event_type] = channel
        return channel

    def queue_depth(self, event_type: str) -> int:
        q = self._work_queues.get(event_type)
        return q.qsize() if q is not None else 0

    async def publish(
        self,
        *,
        event_type: str,
        producer_id: str,
        producer_role: str,
        correlation_id: str,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> WorldEvent:
        """Publish a typed WorldEvent after a confirmed target-application API mutation."""
        event = WorldEvent(
            event_id=f"wevt_{uuid4().hex[:12]}",
            run_id=self.run_id,
            event_type=event_type,
            producer_id=producer_id,
            producer_role=producer_role,
            correlation_id=correlation_id,
            payload=dict(payload or {}),
            status=WorldEventStatus.PUBLISHED,
        )

        if self._closed[0]:
            event.status = WorldEventStatus.DROPPED
            self._dropped_count += 1
            self._history.append(event)
            return event

        if event_type in self.broadcast_event_types:
            channel = self._get_broadcast_channel(event_type)
            accepted, evicted = await channel.publish(event, policy=self.backpressure_policy)
            if evicted is not None:
                evicted.status = WorldEventStatus.DROPPED
                self._dropped_count += 1
            if not accepted:
                event.status = WorldEventStatus.DROPPED
                self._dropped_count += 1
            else:
                self._published_count += 1
            self._history.append(event)
            return event

        queue = self._get_work_queue(event_type)
        if queue.full():
            if self.backpressure_policy == "drop_newest":
                event.status = WorldEventStatus.DROPPED
                self._dropped_count += 1
                self._history.append(event)
                return event

            if self.backpressure_policy == "drop_oldest":
                try:
                    oldest = queue.get_nowait()
                    oldest.status = WorldEventStatus.DROPPED
                    self._dropped_count += 1
                except asyncio.QueueEmpty:
                    pass
                queue.put_nowait(event)
                self._published_count += 1
                self._history.append(event)
                return event

            # Backpressure policy: block with bounded timeout
            wait_s = self.publish_timeout_seconds if timeout is None else timeout
            try:
                await asyncio.wait_for(queue.put(event), timeout=max(0.0, wait_s))
            except TimeoutError:
                event.status = WorldEventStatus.DROPPED
                self._dropped_count += 1
                self._history.append(event)
                return event
            self._published_count += 1
            self._history.append(event)
            return event

        queue.put_nowait(event)
        self._published_count += 1
        self._history.append(event)
        return event

    async def consume(
        self,
        event_type: str,
        *,
        consumer_id: str = "consumer",
        timeout: float = 5.0,
    ) -> WorldEvent | None:
        """Consume the next typed WorldEvent for `event_type`, returning None on timeout."""
        if event_type in self.broadcast_event_types:
            channel = self._get_broadcast_channel(event_type)
            raw_event = await channel.consume(
                consumer_id,
                timeout=timeout,
                closed_flag=self._closed,
            )
            if raw_event is None:
                return None
            # Return an independent copy per broadcast consumer so ack/expire transitions stay isolated
            delivered = raw_event.model_copy(update={"status": WorldEventStatus.DELIVERED})
            self._delivered_count += 1
            return delivered

        queue = self._get_work_queue(event_type)
        try:
            event = await asyncio.wait_for(queue.get(), timeout=max(0.0, timeout))
        except TimeoutError:
            return None
        event.status = WorldEventStatus.DELIVERED
        self._delivered_count += 1
        return event

    def ack(self, event: WorldEvent) -> WorldEvent:
        """Mark a delivered WorldEvent as successfully processed."""
        event.status = WorldEventStatus.PROCESSED
        self._processed_count += 1
        return event

    def expire(self, event: WorldEvent) -> WorldEvent:
        """Mark a delivered or stale WorldEvent as expired/unhandled."""
        event.status = WorldEventStatus.EXPIRED
        self._expired_count += 1
        return event

    def recent_events(self, event_type: str | None = None, *, limit: int = 50) -> list[WorldEvent]:
        events = list(self._history)
        if event_type is not None:
            events = [ev for ev in events if ev.event_type == event_type]
        return events[-limit:]

    def stats(self) -> WorldBusStats:
        return WorldBusStats(
            published_count=self._published_count,
            delivered_count=self._delivered_count,
            processed_count=self._processed_count,
            dropped_count=self._dropped_count,
            expired_count=self._expired_count,
            max_queue_size=self.max_queue_size,
            queue_depths={k: q.qsize() for k, q in self._work_queues.items()},
            broadcast_depths={k: len(ch.events) for k, ch in self._broadcasts.items()},
        )

    async def close(self) -> None:
        self._closed[0] = True
        for channel in self._broadcasts.values():
            await channel.notify_close()