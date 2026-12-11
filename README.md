# Groww Market Dashboard v18.2 — Supabase config NameError fix

This is a drop-in repair for the `NameError` raised at the call to `_supabase_auth_config()`.

## Exact fix

The previous v18.2 source called `_supabase_auth_config()` near the dashboard authentication section, but the helper definition was missing. This version restores the helper before its first use. It reads the `[auth]` table from Streamlit Secrets, also supports the equivalent environment variables, and safely handles deployments where Secrets have not been configured so the app can show its setup screen instead of crashing.

It rejects Supabase secret/service-role keys; configure only the public anon or publishable key.

## Repository layout

Upload the *contents* of this package to the root of your GitHub repository:

```text
repository-root/
├── groww_market_dashboard_v18_2.py
├── chart_component/
│   └── index.html
├── requirements.txt
├── .gitignore
└── .streamlit/
    ├── config.toml
    └── secrets.toml.example
```

Do not upload `.streamlit/secrets.toml.example` as real secrets. The example is only a template. Configure actual values in Streamlit Cloud → Manage app → Settings → Secrets.

## Streamlit Cloud main file

Set the Main file path to:

`groww_market_dashboard_v18_2.py`

## Streamlit Secrets

Paste this into Streamlit Cloud → Manage app → Settings → Secrets, replacing the placeholders with your own values:

```toml
[auth]
supabase_url = "https://YOUR_PROJECT_REF.supabase.co"
supabase_anon_key = "YOUR_PUBLIC_ANON_OR_PUBLISHABLE_KEY"
redirect_url = "https://YOUR-APP.streamlit.app"
```

Use the public anon/publishable key for the same Supabase project as the URL. Never use the Supabase service-role or `sb_secret_...` key.

## Deploy

1. Replace the existing main Python file with this version.
2. Upload `chart_component/` beside the Python file.
3. Confirm Streamlit Cloud is deploying the same repository and branch you updated.
4. Set the Main file path shown above.
5. Keep your existing Supabase Secrets unchanged if they already use the `[auth]` names above.
6. Reboot the Streamlit app.

The patch does not change your Supabase project or registered user accounts.

## Email confirmation: use an OTP instead of a redirect link

Streamlit does not reliably receive URL hash fragments from a browser redirect. Supabase's default confirmation link verifies the account and then redirects with session tokens in the URL fragment; the browser may appear to route back to Streamlit without the app being able to consume that fragment. This build provides an in-app OTP verification screen, which avoids that redirect dependency.

In Supabase Dashboard:

1. Open **Authentication → Email Templates → Confirm signup**.
2. Change the confirmation email body to include the one-time code variable `{{ .Token }}`. For example:

```html
<h2>Confirm your email address</h2>
<p>Enter this confirmation code in the Groww Trading Terminal:</p>
<p style="font-size: 24px; font-weight: bold; letter-spacing: 4px;">{{ .Token }}</p>
<p>This code is for confirming your dashboard account. Do not share it.</p>
```

3. Save the template. Keep **Confirm email** enabled under Authentication → Providers → Email.
4. Deploy this updated application. On Create account, the app stores the pending email and displays the Verify email tab. Choose **Verify email**, enter the same email address and the code from the email, then click **Confirm email**.
5. If needed, use **Resend confirmation email**. Supabase applies rate limits, so wait before requesting another message.

The app verifies the code using Supabase Auth `POST /verify` with `type: signup`, email, and token. A successful response signs the user into the dashboard; then the user can connect their own Groww account.

If you continue using the old link-based email template, clicking the link may still confirm the user inside Supabase, but it may redirect back to Streamlit without a session the Python app can read. After confirmation, return to the app and use **Sign in**. For the most reliable flow, use the OTP template above.

## Full-screen compact edition
Deploy the same entry point, `groww_market_dashboard_v18_2.py`. Install requirements and run `streamlit run groww_market_dashboard_v18_2.py`. Keep existing Supabase secrets and OTP template. Replace the chart_component directory as well as the Python file and requirements. The chart iframe uses viewport-relative CSS on desktop and resizes its internal chart on iframe resize. Long tables have bounded height. Page scrolling remains available on smaller displays and expanded order forms so controls are never deliberately hidden. Browser validation and authenticated API testing are required before live use. No automated trading or new broker endpoints are included. Portfolio and option-chain graphs use only fields returned by Groww.
