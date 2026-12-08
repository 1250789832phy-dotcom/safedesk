"""Run the SafeDesk ASGI core inside the DI-GI host without a network listener."""

import asyncio
import json
import os
import re
import sys
import traceback
from pathlib import Path
from urllib.parse import unquote


CHUNK_SIZE = 64 * 1024


async def handle(app, directory, message):
    key = message["id"]
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("invalid internal request ID")
    source = directory / (key + ".in")
    destination = directory / (key + ".out")
    headers = [(k.encode("ascii"), v.encode("latin1")) for k, v in message["headers"]]
    raw = message["pathname"]
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "method": message["method"], "scheme": "http",
        "path": unquote(raw), "raw_path": raw.encode("ascii"),
        "root_path": "", "query_string": message["query"].encode("ascii"),
        "headers": headers, "client": ("127.0.0.1", 0),
    }
    inbound = source.open("rb") if source.is_file() else None
    done = False
    status = None
    outgoing = []
    try:
        with destination.open("xb") as target:
            async def receive():
                nonlocal done
                if done:
                    await asyncio.Future()
                chunk = await asyncio.to_thread(inbound.read, CHUNK_SIZE) if inbound else b""
                done = not chunk
                return {"type": "http.request", "body": chunk, "more_body": not done}

            async def send(event):
                nonlocal status, outgoing
                if event["type"] == "http.response.start":
                    status = event["status"]
                    outgoing = [[k.decode("ascii"), v.decode("latin1")] for k, v in event["headers"]]
                elif event["type"] == "http.response.body":
                    await asyncio.to_thread(target.write, event.get("body", b""))

            await app(scope, receive, send)
    finally:
        if inbound:
            inbound.close()
    if status is None:
        raise RuntimeError("missing ASGI response")
    return {"id": key, "status": status, "headers": outgoing}


async def serve(directory):
    protocol_stdout = sys.stdout
    sys.stdout = sys.stderr
    profile = os.getenv("DIGI_STUDIO_PROFILE")
    if profile:
        from fastapi import FastAPI
        from apps.api.studio import register_studio

        profile_dir = Path(profile).resolve()
        profile_dir.mkdir(parents=True, exist_ok=True)
        app = FastAPI()
        register_studio(app, profile_dir / "studio-settings.json")

        @app.get("/health")
        def health():
            return {"status": "ok", "profile": "studio-only"}
    else:
        from apps.api.main import app

    async def dispatch(message):
        try:
            reply = await handle(app, directory, message)
        except Exception:
            traceback.print_exc()
            reply = {"id": message.get("id"), "error": True}
        print(json.dumps(reply, ensure_ascii=True), file=protocol_stdout, flush=True)

    active = set()
    while line := await asyncio.to_thread(sys.stdin.buffer.readline):
        job = asyncio.create_task(dispatch(json.loads(line)))
        active.add(job)
        job.add_done_callback(active.discard)
    if active:
        await asyncio.gather(*active, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(serve(Path(sys.argv[1])))
