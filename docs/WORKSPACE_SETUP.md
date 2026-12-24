# Connecting Work Accounts (Google Workspace & Microsoft 365)

Sift supports **live federated search** across your work emails, chats, and cloud drives alongside your local files — without caching sensitive messages permanently to disk.

OAuth tokens are stored locally in your Sift data directory (`tokens.json`, `0600` permissions on Linux/macOS) and never committed to git.

---

## 0. Team / IT Deployment (One-Click SSO for End Users)

Only **one person / IT admin** needs to create the OAuth Client ID(s) below. Distribute them via **environment variables** or a **`sift_managed.json`** file, and every employee just clicks **Sign in with Google** or **Sign in with Microsoft** — no Client ID entry required.

**Option A — Environment variables** (highest precedence):

```bash
export SIFT_GOOGLE_CLIENT_ID="YOUR_GOOGLE_CLIENT_ID.apps.googleusercontent.com"
# Optional: export SIFT_GOOGLE_CLIENT_SECRET="..."
export SIFT_MICROSOFT_CLIENT_ID="YOUR_ENTRA_CLIENT_ID"
export SIFT_MICROSOFT_TENANT_ID="YOUR_TENANT_ID"   # or "organizations"
# Optional: export SIFT_MICROSOFT_CLIENT_SECRET="..."
```

On Windows PowerShell:

```powershell
$env:SIFT_GOOGLE_CLIENT_ID="YOUR_GOOGLE_CLIENT_ID.apps.googleusercontent.com"
$env:SIFT_MICROSOFT_CLIENT_ID="YOUR_ENTRA_CLIENT_ID"
$env:SIFT_MICROSOFT_TENANT_ID="YOUR_TENANT_ID"
```

**Option B — Managed JSON file** (copy [`sift_managed.example.json`](../sift_managed.example.json) to `sift_managed.json` in the repo root, in Sift's data directory, or point `SIFT_MANAGED_CONFIG` to a shared path):

```json
{
  "google_client_id": "YOUR_GOOGLE_CLIENT_ID.apps.googleusercontent.com",
  "google_enable_gmail": true,
  "google_enable_drive": true,
  "google_enable_chat": true,
  "microsoft_client_id": "YOUR_ENTRA_CLIENT_ID",
  "microsoft_tenant_id": "YOUR_TENANT_ID",
  "microsoft_enable_mail": true,
  "microsoft_enable_files": true,
  "microsoft_enable_teams": true
}
```

Precedence: **environment variables → `sift_managed.json` → Settings UI (SQLite)**.

---

## 1. Google Workspace (Work Account)

Searches: **Gmail**, **Google Drive** (including Shared Drives), and **Google Chat** (requires Business/Enterprise Google Workspace).

### Setup Steps (Google Cloud Console)
1. Create or select a project in the [Google Cloud Console](https://console.cloud.google.com/).
2. Enable these APIs under **APIs & Services → Library**:
   - **Gmail API**
   - **Google Drive API**
   - **Google Chat API** *(also configure a minimal Chat app name/icon under Google Chat API → Configuration)*
3. Configure the **OAuth consent screen**:
   - Choose **Internal** (recommended for work/company Workspace accounts — avoids external verification!).
   - Add scopes:
     - `openid`, `email`, `profile`
     - `https://www.googleapis.com/auth/gmail.readonly`
     - `https://www.googleapis.com/auth/drive.readonly`
     - `https://www.googleapis.com/auth/chat.spaces.readonly`
     - `https://www.googleapis.com/auth/chat.messages.readonly`
4. Create an **OAuth Client ID** under **Credentials → Create Credentials → OAuth client ID**:
   - Application type: **Desktop app** (or Web application with authorized redirect URI `http://127.0.0.1:8766/callback`).
5. Paste the **Client ID** (and optional **Client Secret**) into:
   - **Web UI / PySide6 Desktop**: **Settings → Connected work accounts → Google Workspace**, click **Sign in**.
   - **CLI**:
     ```bash
     python -m cli config set google_client_id "YOUR_CLIENT_ID.apps.googleusercontent.com"
     python -m cli connectors connect google
     ```

> **Note:** If your IT admin has not enabled the Google Chat API yet, uncheck **Google Chat** (or leave it on — Sift isolates per-service errors so Gmail and Drive still return results).

---

## 2. Microsoft 365 (Work / School Account)

Searches: **Outlook Mail**, **OneDrive / SharePoint**, and **Microsoft Teams Chat / Channels** via Microsoft Graph Search API.

### Setup Steps (Microsoft Entra ID / Azure Portal)
1. Open [Microsoft Entra admin center](https://entra.microsoft.com/) (or Azure Portal → **App registrations**).
2. Click **New registration**:
   - Name: `Sift Local Search`
   - Supported account types: **Accounts in this organizational directory only** (or **Multitenant** for `organizations`).
   - Redirect URI: **Public client/native (mobile & desktop)** → `http://127.0.0.1:8767/callback`
3. Under **Authentication → Advanced settings**, enable **Allow public client flows** (`PKCE` — no client secret required).
4. Under **API permissions → Add a permission → Microsoft Graph → Delegated permissions**, add:
   - `offline_access`
   - `User.Read`
   - `Mail.Read`
   - `Files.Read.All`
   - `Sites.Read.All`
   - `Chat.Read`
   - `ChannelMessage.Read.All`
5. If your tenant requires admin approval, ask your IT admin to click **Grant admin consent**.
6. Copy your **Application (client) ID** and **Directory (tenant) ID** (or leave Tenant ID as `organizations`).
7. Connect in Sift:
   - **Web UI / PySide6 Desktop**: **Settings → Connected work accounts → Microsoft 365**, click **Sign in**.
   - **CLI**:
     ```bash
     python -m cli config set microsoft_client_id "YOUR_APP_CLIENT_ID"
     python -m cli config set microsoft_tenant_id "YOUR_TENANT_ID_OR_organizations"
     python -m cli connectors connect microsoft
     ```

> **Note:** Microsoft Search API requires Teams `chatMessage` queries to be sent separately from Outlook/OneDrive queries — Sift handles this automatically and isolates any unapproved scope errors.

---

## Searching Across Sources

### Web UI & PySide6 Desktop
- Use the **Mail** and **Chat** filter tabs to narrow directly to emails or chat messages.
- Use the **Source** dropdown (`All sources`, `Local only`, `Google Workspace`, `Microsoft 365`, `Mail (Gmail & Outlook)`, `Chat (GChat & Teams)`).
- Click any remote result to preview the snippet and sender, then click **Open in browser**.

### CLI
```bash
python -m cli connectors status
python -m cli search "quarterly budget" --source all
python -m cli search "deployment issue" --source gchat,teams --bucket chat
python -m cli search "invoice" --source gmail,outlook --bucket mail
python -m cli search "roadmap" --source google
python -m cli search "architecture" --source microsoft
```
