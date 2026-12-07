"""Point d'entrée du backend.

Mode normal (application desktop) : JSON-RPC ligne par ligne sur stdin/stdout.
Aucun port réseau ouvert. Le processus Tauri relaie vers l'interface.

    → {"id": 1, "method": "projects.list", "params": {}}
    ← {"id": 1, "result": [...]}           ou {"id": 1, "error": {"code", "message"}}
    ← {"event": "run.event", "data": {...}}  (notifications)

Mode développement (`--ws PORT`) : même protocole sur un WebSocket lié à
127.0.0.1 et protégé par un jeton, pour afficher l'interface dans un navigateur.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
from typing import Any

from .app import App, RpcError


def _encode(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


async def _handle(app: App, raw: str, send: Any) -> None:
    try:
        msg = json.loads(raw)
    except ValueError:
        await send({"id": None, "error": {"code": "parse_error", "message": "JSON invalide"}})
        return
    mid = msg.get("id")
    try:
        result = await app.call(msg.get("method", ""), msg.get("params") or {})
        await send({"id": mid, "result": result})
    except RpcError as exc:
        await send({"id": mid, "error": {"code": exc.code, "message": str(exc)}})


async def serve_stdio() -> None:
    app = App()
    loop = asyncio.get_running_loop()
    out_lock = asyncio.Lock()

    async def send(obj: dict[str, Any]) -> None:
        line = _encode(obj) + "\n"
        async with out_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def on_event(name: str, data: dict[str, Any]) -> None:
        loop.create_task(send({"event": name, "data": data}))

    app.bus.subscribe(on_event)
    await app.startup()
    await send({"event": "app.ready", "data": app.info()})

    # Lecture de stdin dans un thread : fonctionne aussi avec les tubes anonymes de Windows.
    stdin = sys.stdin.buffer
    pending: set[asyncio.Task[None]] = set()
    while True:
        raw = await asyncio.to_thread(stdin.readline)
        if not raw:
            break  # Tauri a fermé le tube : on s'arrête proprement.
        task = asyncio.create_task(_handle(app, raw.decode("utf-8"), send))
        pending.add(task)
        task.add_done_callback(pending.discard)
    # Répondre aux requêtes en vol (courtes) avant de partir, puis couper les agents.
    if pending:
        await asyncio.wait(pending, timeout=30)
    await app.team.cancel_where()
    for task in list(pending):
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    app.db.close()


async def serve_ws(port: int, token: str) -> None:
    import websockets

    app = App()
    clients: set[Any] = set()
    loop = asyncio.get_running_loop()

    def on_event(name: str, data: dict[str, Any]) -> None:
        payload = _encode({"event": name, "data": data})
        for ws in list(clients):
            loop.create_task(ws.send(payload))

    app.bus.subscribe(on_event)
    await app.startup()

    async def handler(ws: Any) -> None:
        path = getattr(getattr(ws, "request", None), "path", "") or ""
        if f"token={token}" not in path:
            await ws.close(code=4401, reason="jeton invalide")
            return
        clients.add(ws)
        await ws.send(_encode({"event": "app.ready", "data": app.info()}))

        async def send(obj: dict[str, Any]) -> None:
            await ws.send(_encode(obj))

        try:
            async for raw in ws:
                asyncio.create_task(_handle(app, raw, send))
        finally:
            clients.discard(ws)

    async with websockets.serve(handler, "127.0.0.1", port, max_size=64 * 1024 * 1024):
        print(f"ASTRA backend (dev) sur ws://127.0.0.1:{port}/?token={token}", file=sys.stderr, flush=True)
        await asyncio.Future()


def main() -> None:
    parser = argparse.ArgumentParser(prog="astra-backend")
    parser.add_argument("--ws", type=int, help="mode développement : WebSocket local sur ce port")
    parser.add_argument("--token", default=os.environ.get("ASTRA_DEV_TOKEN"), help="jeton du mode WebSocket")
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    if args.ws:
        token = args.token or secrets.token_urlsafe(16)
        asyncio.run(serve_ws(args.ws, token))
    else:
        asyncio.run(serve_stdio())


if __name__ == "__main__":
    main()
