# SARA TRADE 5.0 — functional foundation
Deploy all files to a backup branch of your existing GitHub repository. Keep Streamlit secrets unchanged. Entry point: groww_market_dashboard_v18_2.py. Locally: pip install -r requirements.txt; streamlit run groww_market_dashboard_v18_2.py.

After Supabase sign-in, connect Groww or select Continue to research without Groww. Offline: Strategies > Historical data > import CSV (time,open,high,low,close, optional volume,oi). Backtest Lab runs existing EMA/bracket engine. Practice > Practice a day simulates next-open orders with virtual capital. Export trades before logout; state is session-only. No real orders in practice. Live trading remains separately gated.

Historical downloader requests selected instrument in batches; failures are shown, authorization errors stop download. No guarantee of complete coverage. No new permanent warehouse or background worker. Existing chart streaming retained; no measured latency. Existing broker facilities are not live-tested. No full Groww parity. Tests: python -m unittest discover -s tests -v. Browser and authenticated integration tests still required. Do not deploy to real-money users until validated.
