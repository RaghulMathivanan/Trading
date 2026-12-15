# SARA TRADE Ultimate — Streamlit foundation
Deploy the entire folder to the existing repository. Entry point: groww_market_dashboard_v18_2.py. Retain existing Streamlit secrets and Supabase email OTP settings. Install requirements.txt for local use and run `streamlit run groww_market_dashboard_v18_2.py`.

New: five workspace navigation groups, chart-first home with four broker quote cards, responsive full-width layout and quick actions. Home quotes are on-demand snapshots, not streaming. Existing v3.2 broker integration, instrument filtering, historical batch download, CSV import, paper trading and guarded live orders are retained. No new live automation.

Limitations: browser and broker testing not performed; historical coverage depends on permissions; no persistent warehouse, background scheduler, full AI assistant, complete bilingual UI or exact mockup parity. Streamlit free hosting may sleep and cannot guarantee low latency. Paper balances remain session-only. Keep previous deployment as rollback.
