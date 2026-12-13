# Authentication architecture update

- Dashboard identity is managed by Supabase email/password authentication.
- Signup confirmation uses an email OTP entered into the Streamlit app. This avoids relying on browser URL hash fragments after Supabase's confirmation redirect.
- OTP verification is sent to Supabase Auth `POST /verify` with `type=signup`, email, and token.
- A successful verification response is checked against `/auth/v1/user` before the app accepts the user identity.
- Groww API credentials remain a separate per-user connection and are not stored in Supabase or shared Streamlit Secrets.
- See `EMAIL_CONFIRMATION_TEMPLATE.html` and the README for the required Supabase Confirm signup email template.
