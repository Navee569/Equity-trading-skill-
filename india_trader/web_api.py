"""Authenticated FastAPI viewer and settings API for the paper dashboard."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import threading

from .web_dashboard import snapshot
from .web_settings import FILES, SettingsError, save_settings
from .entry_control import control_path, read_control, set_control, EntryControlError
from .paper_lifecycle import _state_lock
from .push_notifications import (PushError, public_key as push_public_key,
                                 subscribe as push_subscribe,
                                 unsubscribe as push_unsubscribe,
                                 subscription_status)
from .provider_credentials import (CredentialError, credential_status,
                                   save_credential, delete_credential)
from .market_data_manager import provider_token_status
from .ai_credentials import AIKeyError, save_key, remove_key, status as ai_key_status
from .ai_api_providers import APIAdapter, ENDPOINTS
from .ai_provider import AIProviderError
from .paper_portfolios import (PortfolioError, start_new, list_portfolios,
                               archived_portfolio, recover_transition)


def ensure_ui_token(root):
    supplied = os.environ.get("DAY_TRADER_UI_TOKEN", "").strip()
    if supplied:
        if len(supplied) < 24:
            raise ValueError("DAY_TRADER_UI_TOKEN must contain at least 24 characters")
        return supplied, "process environment"
    path = Path(root) / "trader/state/ui-access-token.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        try:
            with path.open("x", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(36) + "\n")
            if os.name != "nt":
                path.chmod(0o600)
        except FileExistsError:
            pass
    token = path.read_text(encoding="utf-8").strip()
    if len(token) < 24:
        raise ValueError("UI access token file is invalid")
    return token, str(path)


def create_app(root=None, token=None, frontend_dist=None):
    """Build the UI server. A token is mandatory even on localhost."""
    try:
        from fastapi import Depends, FastAPI, Header, HTTPException, Request
        from fastapi.responses import HTMLResponse, StreamingResponse
        from fastapi.staticfiles import StaticFiles
    except ImportError as exc:
        raise RuntimeError("install requirements-web.txt before starting the dashboard") from exc
    root = Path(root or Path.cwd()).resolve()
    recover_transition(root)
    expected = token or os.environ.get("DAY_TRADER_UI_TOKEN")
    if not expected or len(expected) < 24:
        raise ValueError("a strong local dashboard access token is required")
    dist = Path(frontend_dist or root / "frontend/dist")
    app = FastAPI(title="Day Trader India paper dashboard", docs_url=None,
                  redoc_url=None, openapi_url=None)
    token_lock = threading.Lock()
    token_path = root / "trader/state/ui-access-token.txt"
    file_managed = (not os.environ.get("DAY_TRADER_UI_TOKEN") and token_path.is_file()
                    and secrets.compare_digest(token_path.read_text(encoding="utf-8").strip(), expected))

    def authorize(authorization: str | None = Header(default=None)):
        current = token_path.read_text(encoding="utf-8").strip() if file_managed else expected
        if not authorization or not authorization.startswith("Bearer ") or \
                not secrets.compare_digest(authorization[7:], current):
            raise HTTPException(status_code=401, detail="Dashboard access required")
        return True

    @app.get("/api/dashboard/access-key", dependencies=[Depends(authorize)])
    def dashboard_key_status():
        return {"editable": file_managed,
                "source": "dashboard" if file_managed else "server"}

    @app.put("/api/dashboard/access-key", dependencies=[Depends(authorize)])
    def change_dashboard_key(payload: dict, authorization: str = Header()):
        nonlocal expected
        if not file_managed:
            raise HTTPException(status_code=409, detail="Access key is controlled by the server environment")
        new_key = payload.get("new_key")
        if not isinstance(new_key, str) or len(new_key) < 24 or len(new_key) > 256 or new_key != new_key.strip():
            raise HTTPException(status_code=400, detail="Use a key of 24–256 characters without surrounding spaces")
        with token_lock:
            if not token_path.is_file():
                raise HTTPException(status_code=409, detail="Access key is controlled outside the dashboard")
            current = token_path.read_text(encoding="utf-8").strip()
            if not secrets.compare_digest(authorization[7:], current):
                raise HTTPException(status_code=401, detail="Dashboard access required")
            if secrets.compare_digest(new_key, current):
                raise HTTPException(status_code=400, detail="Choose a different key")
            temp_path = token_path.with_name(token_path.name + "." + secrets.token_hex(8) + ".new")
            try:
                with temp_path.open("x", encoding="utf-8") as handle:
                    handle.write(new_key + "\n")
                if os.name != "nt":
                    temp_path.chmod(0o600)
                os.replace(temp_path, token_path)
            except OSError:
                temp_path.unlink(missing_ok=True)
                raise HTTPException(status_code=500, detail="Could not save the new access key")
            expected = new_key
        return {"status": "CHANGED"}

    @app.middleware("http")
    async def safe_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/overview", dependencies=[Depends(authorize)])
    def overview():
        return snapshot(root)

    @app.get("/api/strategy-comparison", dependencies=[Depends(authorize)])
    def strategy_comparison():
        # Point 7 is strictly read-only. A separate operator-configured
        # F11 report directory is used; the browser cannot pass arbitrary
        # filesystem paths. No raw order journals or broker secrets leave
        # the server, and it never triggers a study or trading worker.
        from .gemini_dashboard_review import latest_review
        from .gemini_dashboard_historical import latest_historical_review
        study = latest_review()
        # Operator-provided, read-only, private on-disk report only. No
        # request-selected path and never an external URL or broker action.
        study["historical_net_and_regimes"] = latest_historical_review()
        return study

    @app.get("/api/market/next-session", dependencies=[Depends(authorize)])
    def next_nse_cash_session(refresh: bool = False):
        # Separate bounded, cached lookup: never block the 5-second SSE stream
        # on an external exchange-calendar request.
        from .next_market_session import next_session
        return next_session(root, refresh=refresh)

    @app.get("/api/market/execution-status", dependencies=[Depends(authorize)])
    def current_nse_execution_status():
        """Read-only proof: a live NSE cash window is not an individual fill."""
        from .market_session_runtime import (STATE, _read, _clock,
                                             current_window)
        at = _clock()
        evidence = _read(root / STATE)
        active = current_window(at.date(), root=root, now=at)
        proof_today = (evidence is not None and
                       evidence.get("date") == at.date().isoformat())
        return {
            "as_of": at.isoformat(),
            "status": ("VERIFIED_CONTINUOUS_CASH_WINDOW" if active else
                       "NO_VERIFIED_EXECUTION_WINDOW"),
            "market_status": (evidence.get("live_exchange_status")
                              if proof_today else None),
            "reason": (evidence.get("reason") if proof_today
                       else "SESSION_PROOF_NOT_AVAILABLE"),
            "observed_at": evidence.get("at") if proof_today else None,
            "session_kind": active.get("kind") if active else None,
            "continuous_start_at": active.get("start_at") if active else None,
            "continuous_end_at": active.get("end_at") if active else None,
            "instrument_specific_eligibility_verified": False,
            "per_ticker_fresh_quote_and_depth_required": True,
            "paper_only": True,
            "live_orders_enabled": False,
            "orders_possible": False,
        }

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok", "paper_only": True}

    @app.get("/api/stream", dependencies=[Depends(authorize)])
    async def stream(request: Request):
        async def events():
            while not await request.is_disconnected():
                try:
                    payload = json.dumps(snapshot(root), allow_nan=False, separators=(",", ":"))
                    yield f"event: snapshot\ndata: {payload}\n\n"
                except (OSError, ValueError, TypeError) as exc:
                    yield "event: error\ndata: " + json.dumps(
                        {"message": "dashboard state unavailable", "type": type(exc).__name__}) + "\n\n"
                await asyncio.sleep(5)
        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store",
                                          "X-Accel-Buffering": "no"})

    @app.put("/api/settings/{section}", dependencies=[Depends(authorize)])
    async def update_settings(section: str, request: Request):
        if section not in FILES:
            raise HTTPException(status_code=404, detail="Unknown settings section")
        raw = await request.body()
        if len(raw) > 64_000:
            raise HTTPException(status_code=413, detail="Settings payload too large")
        try:
            payload = json.loads(raw)
            if section == "paper":
                with _state_lock(root / "trader/state/paper-lifecycle.json"):
                    return save_settings(root, section, payload)
            return save_settings(root, section, payload)
        except (SettingsError, ValueError, TypeError, KeyError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/credentials", dependencies=[Depends(authorize)])
    def credential_overview():
        return {"providers": provider_token_status(root, compose_dir="/run/secrets"),
                "paper_only": True}

    @app.put("/api/credentials/{provider}", dependencies=[Depends(authorize)])
    async def credential_update(provider: str, request: Request):
        raw = await request.body()
        if len(raw) > 8192:
            raise HTTPException(status_code=413, detail="Credential payload too large")
        try:
            result = save_credential(root, provider, json.loads(raw))
            result["effective"] = credential_status(root, compose_dir="/run/secrets")[provider]
            return result
        except (CredentialError, OSError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/credentials/{provider}", dependencies=[Depends(authorize)])
    def credential_delete(provider: str):
        try:
            result = delete_credential(root, provider)
            result["effective"] = credential_status(root, compose_dir="/run/secrets")[provider]
            return result
        except (CredentialError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    ai_adapter = APIAdapter(root)

    @app.get("/api/ai-providers", dependencies=[Depends(authorize)])
    def ai_provider_status():
        return {"providers": ai_key_status(root), "paper_only": True}

    @app.put("/api/ai-providers/{provider}/key", dependencies=[Depends(authorize)])
    async def ai_provider_key_save(provider: str, request: Request):
        raw = await request.body()
        if len(raw) > 8192:
            raise HTTPException(status_code=413, detail="AI key payload too large")
        try:
            return {"status": save_key(root, provider, json.loads(raw)), "paper_only": True}
        except (AIKeyError, OSError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/ai-providers/{provider}/key", dependencies=[Depends(authorize)])
    def ai_provider_key_remove(provider: str):
        try:
            return {"status": remove_key(root, provider), "paper_only": True}
        except (AIKeyError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/ai-providers/{provider}/models", dependencies=[Depends(authorize)])
    def ai_provider_models(provider: str):
        if provider not in ENDPOINTS:
            raise HTTPException(status_code=404, detail="Unknown AI provider")
        try:
            return {"models": ai_adapter.models(provider), "paper_only": True}
        except (AIProviderError, AIKeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ai-providers/{provider}/test", dependencies=[Depends(authorize)])
    async def ai_provider_test(provider: str, request: Request):
        if provider not in ENDPOINTS:
            raise HTTPException(status_code=404, detail="Unknown AI provider")
        raw = await request.body()
        if len(raw) > 4096:
            raise HTTPException(status_code=413, detail="Test payload too large")
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or set(payload) != {"model", "reasoning", "free_tier_confirmed"}:
                raise ValueError("model, reasoning and free-tier confirmation required")
            from .ai_api_providers import MODEL_ID
            if not isinstance(payload["model"], str) or not MODEL_ID.fullmatch(payload["model"]) or \
                    not isinstance(payload["reasoning"], str) or \
                    type(payload["free_tier_confirmed"]) is not bool:
                raise ValueError("invalid model test configuration")
            spec = {"provider": provider, "model": payload["model"],
                    "reasoning": payload["reasoning"],
                    "free_tier_confirmed": payload["free_tier_confirmed"],
                    "max_prompt_chars": 2000, "timeout_seconds": 20}
            schema = {"type": "object", "properties": {"ok": {"type": "boolean"}},
                      "required": ["ok"], "additionalProperties": False}
            await asyncio.to_thread(ai_adapter.invoke, spec,
                'Return exactly {"ok":true}. No market or account data is supplied.',
                schema, 1000)
            return {"status": "READY", "paper_only": True}
        except (AIProviderError, AIKeyError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/controls/entry-halt", dependencies=[Depends(authorize)])
    async def entry_halt(request: Request):
        raw = await request.body()
        if len(raw) > 4096:
            raise HTTPException(status_code=413, detail="Control payload too large")
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or set(payload) != {"halted", "reason"}:
                raise EntryControlError("halted and reason required")
            state = root / "trader/state/paper-lifecycle.json"
            target = control_path(state)
            set_control(target, payload["halted"], payload["reason"])
            # Wait for an in-flight paper cycle before acknowledging the change.
            def settled_control():
                with _state_lock(state):
                    return read_control(target)
            control = await asyncio.to_thread(settled_control)
            if payload["halted"]:
                from .overnight_entry_controls import revoke_all_for_global_halt
                revocation = await asyncio.to_thread(revoke_all_for_global_halt, root)
                return {"entry_control": control,
                        "entry_revocation": revocation,
                        "status": revocation["status"],
                        "paper_only": True}
            return {"entry_control": control, "status": "ENTRIES_RESUMED",
                    "paper_only": True}
        except (EntryControlError, ValueError, TypeError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/paper-portfolios", dependencies=[Depends(authorize)])
    def paper_portfolio_list():
        try:
            return list_portfolios(root)
        except (PortfolioError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/paper-portfolios/{portfolio_id}", dependencies=[Depends(authorize)])
    def paper_portfolio_archive(portfolio_id: str):
        try:
            return archived_portfolio(root, portfolio_id)
        except (PortfolioError, OSError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/paper-portfolios", dependencies=[Depends(authorize)])
    async def paper_portfolio_new(request: Request):
        raw = await request.body()
        if len(raw) > 4096:
            raise HTTPException(status_code=413, detail="Portfolio request too large")
        try:
            return await asyncio.to_thread(start_new, root, json.loads(raw))
        except (PortfolioError, OSError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/overnight/{strategy}", dependencies=[Depends(authorize)])
    def overnight_account_view(strategy: str):
        if strategy not in ("swing", "positional"):
            raise HTTPException(status_code=404, detail="Unknown overnight strategy")
        return snapshot(root)["overnight"][strategy]

    @app.post("/api/overnight/{strategy}/init", dependencies=[Depends(authorize)])
    async def overnight_account_create(strategy: str, request: Request):
        if strategy not in ("swing", "positional"):
            raise HTTPException(status_code=404, detail="Unknown overnight strategy")
        raw = await request.body()
        if len(raw) > 2048:
            raise HTTPException(status_code=413, detail="Overnight account request too large")
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or set(payload) != {
                "confirmation", "initial_capital_inr"} or (
                payload["confirmation"] != "CREATE OVERNIGHT PAPER ACCOUNT"):
                raise ValueError("Explicit paper-only account confirmation required")
            from .overnight_paper import initialize
            return await asyncio.to_thread(initialize, root, strategy,
                                           payload["initial_capital_inr"])
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=type(exc).__name__) from exc

    @app.post("/api/overnight/{strategy}/cancel-buys", dependencies=[Depends(authorize)])
    async def overnight_buy_revoke(strategy: str, request: Request):
        if strategy not in ("swing", "positional"):
            raise HTTPException(status_code=404, detail="Unknown overnight strategy")
        raw = await request.body()
        if len(raw) > 512:
            raise HTTPException(status_code=413, detail="Cancellation payload too large")
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or set(payload) != {"confirmation"}:
                raise ValueError("Explicit cancellation confirmation required")
            from .overnight_entry_controls import cancel_pending_buys
            return await asyncio.to_thread(
                cancel_pending_buys, root, strategy,
                confirmation=payload["confirmation"])
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=type(exc).__name__) from exc

    @app.post("/api/overnight/{strategy}/cancel", dependencies=[Depends(authorize)])
    async def overnight_batch_cancel(strategy: str, request: Request):
        if strategy not in ("swing", "positional"):
            raise HTTPException(status_code=404, detail="Unknown overnight strategy")
        raw = await request.body()
        if len(raw) > 2048:
            raise HTTPException(status_code=413, detail="Cancellation request too large")
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or set(payload) != {
                "batch_id", "reason"}:
                raise ValueError("Explicit cancellation fields required")
            from .overnight_paper import cancel_staged
            return await asyncio.to_thread(cancel_staged,root,strategy,
                                           payload["batch_id"],payload["reason"])
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=type(exc).__name__) from exc

    @app.get("/api/push/key", dependencies=[Depends(authorize)])
    def push_key():
        try:
            return {"public_key": push_public_key(root, create=True),
                    "paper_only": True}
        except (PushError, OSError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/push/status", dependencies=[Depends(authorize)])
    def push_status():
        try:
            return subscription_status(root)
        except (PushError, OSError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/push/subscriptions", dependencies=[Depends(authorize)])
    async def register_push(request: Request):
        raw = await request.body()
        if len(raw) > 4096:
            raise HTTPException(status_code=413, detail="Push subscription too large")
        try:
            return push_subscribe(root, json.loads(raw))
        except (PushError, OSError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/push/subscriptions", dependencies=[Depends(authorize)])
    async def remove_push(request: Request):
        raw = await request.body()
        if len(raw) > 4096:
            raise HTTPException(status_code=413, detail="Push subscription too large")
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or set(payload) != {"endpoint"}:
                raise PushError("push endpoint required")
            return push_unsubscribe(root, payload["endpoint"])
        except (PushError, OSError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if dist.is_dir():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")
    else:
        @app.get("/", response_class=HTMLResponse)
        def not_built():
            return ("<html><body><h1>Dashboard build needed</h1>"
                    "<p>Run npm install and npm run build inside frontend, then restart this server.</p>"
                    "</body></html>")
    return app


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m india_trader web",
                                     description="Local authenticated paper dashboard")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(argv)
    try:
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Stage 6 dashboard binds to loopback only; remote hosting is Stage 7")
        if not 1024 <= args.port <= 65535:
            raise ValueError("port must be between 1024 and 65535")
        root = Path.cwd()
        token, source = ensure_ui_token(root)
        app = create_app(root, token)
        import uvicorn
        print("Paper dashboard access token: " + source, flush=True)
        print(f"Open http://127.0.0.1:{args.port} on this computer", flush=True)
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning",
                    access_log=False)
        return 0
    except (RuntimeError, ValueError, OSError, ImportError) as exc:
        print("web: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
