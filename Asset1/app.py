"""Layer 1: the application. A local web page for the analyst; the agent works behind it.

    python app.py        then open http://127.0.0.1:8010
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from agent import FICTIONAL_NOTE, Agent, AgentProblem, Conversation
from ontology import Ontology
from tools import Tools

WEB = Path(__file__).resolve().parent / "web"
PORT = int(os.environ.get("ASSET1_PORT", "8010"))
MAX_CONVERSATIONS, MAX_QUESTIONS = 50, 20            # kept in memory only; gone after a restart
HEADERS = {"Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
FILES = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}


def build_app(agent: Optional[Any] = None, tools: Optional[Tools] = None) -> Starlette:
    if agent is None:
        from server import build_server
        tools = tools or Tools()
        agent = Agent(build_server(tools))
    talks: OrderedDict[str, dict] = OrderedDict()

    async def page(request: Request) -> FileResponse:
        return FileResponse(WEB / FILES[request.url.path], headers=HEADERS)

    async def about(request: Request) -> JSONResponse:
        """What the application knows, read from the ontology and the data. Nothing on the page is a fixed list."""
        ont = tools.ont if tools else Ontology()
        out = {"bank": ont.groups["entities"]["our_bank"]["meaning"], "today": str(ont.reference_date), "model": getattr(agent, "model", ""),
               "ratios": [{"name": r["name"], "meaning": r["meaning"], "formula": r["formula"]} for r in ont.ratios.values()],
               "facts": [f["name"] for f in ont.facts.values()], "companies": []}
        try:
            out["companies"] = [c["name"] for c in (await asyncio.to_thread(tools.companies)).values()] if tools else []
        except Exception:                        # the page still opens if the database sleeps; the question then shows the problem
            pass
        return JSONResponse(out, headers=HEADERS)

    async def ask(request: Request) -> Any:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":      # other websites can't send this
            return JSONResponse({"error": "JSON expected."}, 415, HEADERS)
        try:
            body = await request.json()
            question, cid = str(body["question"]), str(body.get("conversation") or "")
        except (ValueError, KeyError, TypeError, AttributeError):
            return JSONResponse({"error": "No question found."}, 400, HEADERS)
        if cid not in talks:
            cid = secrets.token_urlsafe(16)
            talks[cid] = {"conv": Conversation(), "n": 0, "lock": asyncio.Lock()}
            while len(talks) > MAX_CONVERSATIONS:
                talks.popitem(last=False)
        talk, queue = talks[cid], asyncio.Queue()
        talks.move_to_end(cid)

        async def work() -> None:
            try:
                async with talk["lock"]:
                    if talk["n"] >= MAX_QUESTIONS:
                        raise AgentProblem("This conversation is long. Please start a new one.")
                    a = await agent.ask(question, talk["conv"], lambda s: queue.put_nowait({"type": "step", **s}))
                    talk["n"] += 1
                queue.put_nowait({"type": "answer", **asdict(a), "note": FICTIONAL_NOTE if a.fictional else ""})
            except AgentProblem as e:
                queue.put_nowait({"type": "error", "error": str(e)})
            except Exception as e:               # no details on the page: they could contain connection details
                print(f"question failed: {type(e).__name__}")
                queue.put_nowait({"type": "error", "error": "Something went wrong. Please try again."})

        async def lines() -> Any:
            job = asyncio.create_task(work())
            try:
                yield json.dumps({"type": "start", "conversation": cid}) + "\n"
                while True:
                    item = await queue.get()
                    yield json.dumps(item, ensure_ascii=False, default=str) + "\n"
                    if item["type"] != "step":
                        return
            finally:
                job.cancel()                     # the analyst closed the page: stop, so that no more cost arises
        return StreamingResponse(lines(), media_type="application/x-ndjson", headers=HEADERS)

    return Starlette(routes=[*(Route(p, page) for p in FILES), Route("/api/about", about), Route("/api/ask", ask, methods=["POST"])],
                     middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])])


if __name__ == "__main__":
    print(f"Open http://127.0.0.1:{PORT} in your browser. Stop with Ctrl+C.")
    uvicorn.run(build_app(), host="127.0.0.1", port=PORT, log_level="warning")      # only this computer can reach it
