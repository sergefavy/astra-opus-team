"""Bus d'événements : tout ce que l'interface doit voir en temps réel passe ici."""

from __future__ import annotations

import time
from typing import Any, Callable

Listener = Callable[[str, dict[str, Any]], None]


class EventBus:
    def __init__(self) -> None:
        self._listeners: list[Listener] = []

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def emit(self, name: str, data: dict[str, Any]) -> None:
        payload = {"ts": time.time(), **data}
        for listener in list(self._listeners):
            listener(name, payload)
