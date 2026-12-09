# Architecture — v18

## Two independent authentication boundaries

```mermaid
flowchart TD
    B[Visitor browser tab] --> A[Email/password auth component]
    A -->|Password, signup, reset| S[Supabase Auth]
    S -->|Access token| A
    A -->|Access token for validation| P[Streamlit Python session]
    P -->|GET /auth/v1/user validation| S
    P -->|Verified dashboard user ID| G[Groww account connection]
    G -->|Visitor's own Groww access token| C[GrowwAPI client in that Streamlit session]
    C --> F[GrowwFeed for that session]
    C --> M[Orders / option chain / portfolio / margin]
    F --> Q[Live quotes and charts]
```

## Dashboard authentication

- Supabase Auth handles email/password registration, sign-in, email confirmation, password recovery and password reset.
- The browser auth component sends the password directly to Supabase Auth over HTTPS. Passwords are not passed to Streamlit Python or stored in the app.
- The browser component keeps the Supabase app-auth session in tab-scoped `sessionStorage`; this survives reloads in the same tab and is cleared when the tab is closed.
- The component submits the access token to Streamlit. Python verifies it against Supabase Auth's `/auth/v1/user` endpoint before trusting the user identity.
- Only the verified Supabase user ID and email are retained in Python session state. The raw Supabase access token is fingerprinted for duplicate-event suppression.
- Sign-out removes the app identity and disconnects/clears the Groww session.

## Groww broker connection

- A signed-in dashboard user separately enters their own Groww Trading API access token.
- `GrowwAPI`, profile, `GrowwFeed`, subscriptions, pending order state and watchlist are session-scoped.
- Groww tokens are never sent to the browser auth component or Supabase and are not stored in a file, database, GitHub or global Streamlit Secrets.
- Market-history cache scope is a SHA-256 digest of `{supabase_user_id}:{groww_vendor_user_id}`.
- The chart component receives candle and quote payloads only; it never receives Groww credentials.

## Production hardening still required

This is an MVP. For a public real-money trading service, add an audited backend/session layer, managed encrypted credential storage, broker-token revocation/rotation, user/account audit trails, MFA, rate limiting, abuse protection, monitoring and independent security review. Confirm Groww's market-data redistribution and API terms before opening the dashboard to public users.
