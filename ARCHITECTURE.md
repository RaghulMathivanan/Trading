# Architecture — v17

## Per-user request and credential boundary

```mermaid
flowchart TD
    V1[Viewer A browser session] --> S1[Streamlit session A]
    V2[Viewer B browser session] --> S2[Streamlit session B]
    S1 --> C1[GrowwAPI client A]
    S2 --> C2[GrowwAPI client B]
    C1 --> P1[Profile A / permission checks]
    C2 --> P2[Profile B / permission checks]
    C1 --> F1[GrowwFeed A]
    C2 --> F2[GrowwFeed B]
    F1 --> Q1[Quote + historical data A]
    F2 --> Q2[Quote + historical data B]
    Q1 --> UI1[Chart component A]
    Q2 --> UI2[Chart component B]
    S1 --> O1[Orders / option chain / portfolio A]
    S2 --> O2[Orders / option chain / portfolio B]

    M[Public Groww instrument master] --> S1
    M --> S2
```

There is no shared Groww client, access token, feed or order context. `GrowwAPI`, `GrowwFeed`, order-confirmation state and session watchlists are created/held separately in each Streamlit session.

## Data handling

- Public instrument metadata is cached globally because it contains no user's broker data or credentials.
- Historical candles are stored in a local cache directory scoped by a SHA-256-derived account identifier and by CASH/FNO segment.
- Live feed subscriptions are keyed by `(segment, symbol)` and belong to one session.
- The browser chart receives candle/quote payloads only. It does not receive Groww credentials and does not make a localhost request.
- Orders, positions, holdings, margin and option-chain responses are fetched through the active session's own Groww client.

## Security boundary and production target

Streamlit session state prevents normal cross-session reuse, but does not defend against a compromised server or malicious server operator. For a production public service, add an identity provider, an authenticated backend service, encrypted per-user token storage in a managed vault (or an official delegated OAuth mechanism if Groww provides one), audit trails, rate limiting, revocation and a security review. Keep real-money trading disabled until that design has been reviewed.
