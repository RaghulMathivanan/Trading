# Groww Trading Terminal v18.1 — GitHub upload package

## Exact repository layout

Upload the contents of this folder to the **root of the GitHub repository**. Do not upload only the Python file, and do not place the component folders inside another folder.

```text
repository-root/
├── groww_trading_terminal_v18.py
├── auth_component/
│   └── index.html
├── chart_component/
│   └── index.html
├── requirements.txt
├── .gitignore
└── .streamlit/
    ├── config.toml
    └── secrets.toml.example
```

## Streamlit Cloud configuration

- Repository: the GitHub repository containing the layout above.
- Branch: the branch where you uploaded the files (usually `main`).
- Main file path: `groww_trading_terminal_v18.py`.

The app resolves each component directory relative to `Path(__file__).resolve().parent` and requires the files `auth_component/index.html` and `chart_component/index.html`. Linux paths are case-sensitive: use exactly `auth_component` and `chart_component` in lowercase.

## Upload using GitHub web UI

1. Open the repository root (not a subfolder).
2. Choose **Add file → Upload files**.
3. Extract this ZIP on your computer.
4. Drag the extracted contents into the GitHub upload area, including the two folders `auth_component` and `chart_component`.
5. Before committing, verify that GitHub shows the Python file at repository root and each `index.html` under its own component folder.
6. Commit to the branch selected in Streamlit Community Cloud.
7. In Streamlit Cloud, open **Manage app → Settings** and verify the repository, branch and main file path.
8. Reboot the app.

If you prefer Git, extract the ZIP into your local repository and run:

```bash
git add groww_trading_terminal_v18.py auth_component chart_component requirements.txt .streamlit README.md ARCHITECTURE.md .gitignore
git commit -m "Deploy Groww terminal v18.1 with auth component"
git push
```

## Supabase secrets

Configure the Supabase project URL and public anon/publishable key in Streamlit Cloud **Settings → Secrets**:

```toml
[auth]
supabase_url = "https://YOUR_PROJECT_REF.supabase.co"
supabase_anon_key = "YOUR_PUBLIC_ANON_OR_PUBLISHABLE_KEY"
redirect_url = "https://YOUR-APP.streamlit.app"
```

Never use the Supabase service-role key. Do not commit real secrets or Groww access tokens to GitHub.

## Troubleshooting the missing component error

If the app reports `/mount/src/<repo>/auth_component/index.html` is missing, open that exact GitHub repository and branch selected by Streamlit Cloud. Confirm the file exists at that exact path. A common mistake is uploading a nested folder such as `groww_trading_terminal_v18_fixed_package/auth_component/index.html`; that is not the expected path. It must be `auth_component/index.html` directly beside `groww_trading_terminal_v18.py`.

After committing the folders, reboot the Streamlit app. If the problem persists, check Streamlit Cloud's repository/branch/main-file settings and deployment logs.
