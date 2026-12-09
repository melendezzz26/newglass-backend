"""Difusión en memoria de eventos del servidor hacia las conexiones SSE abiertas.

Una sola fuente por proceso (PostgreSQL LISTEN, o un sondeo barato de la
bandeja eventos_sistema si LISTEN no está disponible) alimenta a todas las
conexiones. El costo en la base ya no crece con el número de usuarios ni de
pestañas abiertas, a diferencia del sondeo de 15 s por pestaña.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

CHANNELS = ("pedido", "comparacion", "inventario")


@dataclass(frozen=True)
class ServerEvent:
    channel: str
    data: dict
    event_id: int | None = None


class TooManyStreams(Exception):
    """El proceso o el usuario ya tienen el máximo de conexiones abiertas."""


@dataclass(eq=False)
class Subscription:
    user_id: int
    accepts: Callable[[ServerEvent], bool]
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=200))
    overflowed: bool = False

    def offer(self, event: ServerEvent) -> None:
        """Runs in the subscriber's loop. A slow client gets one resync instead of a backlog."""
        if self.overflowed:
            return
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.overflowed = True
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(ServerEvent("resync", {}))


class EventBroker:
    def __init__(self, source_factory: Callable[["EventBroker"], object] | None = None, *,
                 max_streams: int = 200, max_streams_per_user: int = 5):
        self._source_factory = source_factory
        self._source = None
        self._lock = threading.Lock()
        self._subscriptions: set[Subscription] = set()
        self.max_streams = max_streams
        self.max_streams_per_user = max_streams_per_user

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscriptions)

    def subscribe(self, user_id: int, accepts: Callable[[ServerEvent], bool]) -> Subscription:
        subscription = Subscription(user_id=user_id, accepts=accepts, loop=asyncio.get_running_loop())
        with self._lock:
            if len(self._subscriptions) >= self.max_streams:
                raise TooManyStreams("Demasiadas conexiones de notificaciones abiertas en el servidor.")
            if sum(item.user_id == user_id for item in self._subscriptions) >= self.max_streams_per_user:
                raise TooManyStreams("Tienes demasiadas pestañas con notificaciones abiertas.")
            self._subscriptions.add(subscription)
            start = self._source is None and self._source_factory is not None
            if start:
                self._source = self._source_factory(self)
        if start:
            self._source.start()
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        with self._lock:
            self._subscriptions.discard(subscription)

    def publish(self, event: ServerEvent) -> int:
        """Thread-safe: called from the source thread or from tests."""
        with self._lock:
            targets = [item for item in self._subscriptions if _accepts(item, event)]
        for item in targets:
            try:
                item.loop.call_soon_threadsafe(item.offer, event)
            except RuntimeError:  # Loop already closed: the stream is ending.
                self.unsubscribe(item)
        return len(targets)

    def stop(self) -> None:
        source, self._source = self._source, None
        if source is not None:
            source.stop()


def _accepts(subscription: Subscription, event: ServerEvent) -> bool:
    try:
        return bool(subscription.accepts(event))
    except Exception:  # A broken filter must never break the fan-out to others.
        logger.exception("event_filter_failed")
        return False
