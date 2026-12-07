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
import hmac
import secrets
import signal
import sys
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse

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
            # Toujours de l'UTF-8 : sous Windows, sys.stdout suit la page de code de la console (cp1252).
            sys.stdout.buffer.write(line.encode("utf-8"))
            sys.stdout.buffer.flush()

    def on_event(name: str, data: dict[str, Any]) -> None:
        loop.create_task(send({"event": name, "data": data}))

    app.bus.subscribe(on_event)
    await app.startup()
    await send({"event": "app.ready", "data": app.info()})

    # Lecture de stdin dans un thread démon (fonctionne avec les tubes anonymes de Windows). On lit le descripteur 0
    # directement : un `sys.stdin.buffer.readline()` bloqué garde le verrou du tampon, et Python s'arrête alors par
    # abort() en finalisant stdin (« could not acquire lock … at interpreter shutdown »).
    lines: asyncio.Queue[bytes] = asyncio.Queue()

    def put(line: bytes) -> bool:
        try:
            loop.call_soon_threadsafe(lines.put_nowait, line)
            return True
        except RuntimeError:  # boucle déjà fermée : le backend s'arrête
            return False

    def reader() -> None:
        fd = sys.stdin.fileno()
        pending_bytes = b""
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                if pending_bytes:
                    put(pending_bytes)
                put(b"")
                return
            pending_bytes += chunk
            *complete, pending_bytes = pending_bytes.split(b"\n")
            for line in complete:
                if not put(line + b"\n"):
                    return

    threading.Thread(target=reader, name="stdin-reader", daemon=True).start()
    _install_term_handler(loop, app)

    pending: set[asyncio.Task[None]] = set()
    stop = asyncio.create_task(app.shutdown_requested.wait())
    while True:
        nxt = asyncio.create_task(lines.get())
        done, _ = await asyncio.wait({nxt, stop}, return_when=asyncio.FIRST_COMPLETED)
        if stop in done:
            nxt.cancel()
            break
        raw = nxt.result()
        if not raw:
            break  # Tauri a fermé le tube : on s'arrête proprement.
        task = asyncio.create_task(_handle(app, raw.decode("utf-8"), send))
        pending.add(task)
        task.add_done_callback(pending.discard)
    stop.cancel()
    # Répondre aux requêtes courtes en vol (dont la réponse à app.shutdown), puis couper les agents.
    if pending:
        await asyncio.wait(pending, timeout=5 if app.shutdown_requested.is_set() else 30)
    await app.shutdown()
    for task in list(pending):
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    app.db.close()


def _install_term_handler(loop: asyncio.AbstractEventLoop, app: App) -> None:
    """SIGTERM / SIGINT : même arrêt propre que la fermeture de l'application (agents coupés)."""
    if sys.platform == "win32":
        return
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, app.shutdown_requested.set)
        except (NotImplementedError, RuntimeError):
            pass


# Origines acceptées par le WebSocket de développement (serveur Vite) ; None = client hors navigateur.
DEV_ORIGINS = ["http://127.0.0.1:1420", "http://localhost:1420", None]


def _token_ok(path: str, token: str) -> bool:
    given = (parse_qs(urlparse(path).query).get("token") or [""])[0]
    return hmac.compare_digest(given.encode(), token.encode())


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
        if not _token_ok(path, token):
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

    # Une page web quelconque ne peut pas se connecter : son origine est refusée avant même le jeton.
    async with websockets.serve(handler, "127.0.0.1", port, max_size=64 * 1024 * 1024, origins=DEV_ORIGINS):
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
