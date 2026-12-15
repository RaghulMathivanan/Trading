# SARA TRADE 7.0 Ultra — migration preview
Not production-ready. Keep 6.0 deployed separately. The complete original 6.0 source is retained in legacy/; its features are not all ported to React.

## Local demo (no broker credentials)
Python 3.11+, Node 22 recommended. From root: `python -m venv .venv`, activate it (Windows PowerShell `.venv\Scripts\Activate.ps1`), `pip install -r backend/requirements.txt`. Set `SARA_DEMO=1` (PowerShell `$env:SARA_DEMO='1'`; bash `export SARA_DEMO=1`). Run `uvicorn backend.main:app --host 127.0.0.1 --port 8000`. In another terminal `cd web`, `npm install`, `npm run dev`. Open the Vite URL. Start local demo. Demo prices and candles are synthetic, not exchange data. Do not expose demo publicly.

## Authenticated development
Unset SARA_DEMO. Set backend SUPABASE_URL and SUPABASE_ANON_KEY. Set VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY in web/.env.local (public key only). Existing confirmed users can sign in. Settings accepts Groww access token; initialization is not a verified connection. Cash historical candles and REST quote relay are experimental; no real orders or real-price paper fills in 7.0. No signup/reset UI yet. Never commit tokens. Sessions expire after 30 minutes; restart loses data. Signout currently clears client state, not server token. Do not expose this backend to public internet before adding revocation, rate limiting, bounded sessions/cache, TLS, origin checks and persistent user-scoped storage.

## Cross-platform scaffolds
Web: `npm run build` then serve dist with same-origin /api reverse proxy (including WebSocket upgrade). Native projects: `npx cap add android`, `npx cap add ios`, `npx cap sync`, `npx cap open android` or `npx cap open ios`. Android Studio/JDK required; iOS needs macOS/Xcode. Desktop: install Rust and Tauri platform prerequisites, `npm run tauri -- dev`. Packaging disabled until icons/signing/configuration validated. Native API connectivity needs a deployed HTTPS endpoint, VITE_API_URL, explicit CORS/origin policy and platform network configuration; not implemented/tested. No APK, IPA or installer supplied.

## Scope
Implemented source: responsive React navigation, Lightweight Charts historical chart, local history cache, WebSocket REST quote relay, Supabase verification, Groww SDK adapter, demo paper orders and portfolio, EMA historical CSV simulation using original engine. Browser build unverified. No exchange-timestamped incremental candles, native Groww feed, market mini cards, F&O/MCX/MF screens, persistent accounts, full historical warehouse, continuous automation, or live execution in new frontend. Original modules remain in legacy. For legacy setup see legacy/README.md. Live endpoint deliberately rejects every request.

## Tests
`cd backend; python test_main.py` uses FastAPI TestClient and synthetic data. TEST_RESULTS.txt records actual local results. npm registry access did not complete; frontend build and native builds not verified. Cache benchmark excludes HTTP, rendering, broker and network time. No claim of zero latency.

## Hosting
Start locally at no hosting cost. Static frontend free-tier hosting may be possible after production hardening; FastAPI/WebSocket service needs a separate host or same-origin reverse proxy. Streamlit Cloud cannot directly host this architecture. Keep always-on execution separate and disabled until audited.
