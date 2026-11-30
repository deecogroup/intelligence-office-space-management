# Gmail setup for the parking mailbox

How the app gets permission to read and send mail in the parking mailbox (#41). It uses OAuth
for that one account: the mailbox owner approves the app once, and the app keeps only a
refresh token. The same steps work for both kinds of Gmail account; where they differ it says
so:

- **Google Workspace**: an address on your own domain that opens in Gmail. The app can be
  *Internal*: no Google verification, and the token does not expire.
- **Plain Gmail**: an `@gmail.com` address. The app is *External*; see "Testing mode and
  go-live" below.

**Testing with a person's own mailbox** (until the customer's mailbox is ready): the worker
reads every email that mailbox receives after `CHANNEL_POLL_START_AT` and turns each into a
request. The mailbox owner must agree and sign in themselves; keep `MOCK_LLM=1` so no email
text goes to Claude; and remove the app's access when the test ends (see "Revoking access").
Keep the address in `.env` only, never in the repo.

**The mailbox password is never used by the app and never goes into code, `.env`, Key Vault,
tickets or chat.** The person who holds it types it into Google's own sign-in page, nowhere
else. Turn on 2-Step Verification for the account and keep the password in a password
manager.

## What the app can do

| Permission | Scope | Why |
| --- | --- | --- |
| Read mail | `https://www.googleapis.com/auth/gmail.readonly` | The poller reads new mail by receive time |
| Send mail | `https://www.googleapis.com/auth/gmail.send` | Replies (US-17) and notices (US-16, US-20) |

Nothing else: the app cannot delete, move, label or mark mail as read.

## 1. Google Cloud project (once)

Who: whoever will own the app at Google. For Workspace, someone with an account in the same
Workspace as the mailbox (an admin is easiest). For the customer's mailbox later, prefer an
account the customer controls, so access does not depend on one person at Dee & Co.

1. Open <https://console.cloud.google.com/> and create a project, for example
   "BeBee Parking". For Workspace, check the organisation picker shows your Workspace domain
   first, so the project belongs to it.
2. **APIs and services → Library**: enable the **Gmail API**.
3. **Google Auth Platform** (called "OAuth consent screen" in older consoles):
   - **Branding**: app name "BeBee Parking", support email, developer contact email.
   - **Audience**:
     - Workspace: user type **Internal**. Nothing else to do here.
     - Plain Gmail: user type **External**, publishing status **Testing**, and add the mailbox
       under **Test users**.
   - **Data access**: add the two scopes above, and only those.
4. **Clients → Create client**: application type **Desktop app**, name "BeBee Parking
   worker". Copy the **client ID** and **client secret**.
5. Workspace only: if the admin restricts third-party apps, allow this app under
   **Admin console → Security → Access and data control → API controls**.

## 2. Local `.env` (developers)

In `backend/.env` (gitignored, never commit it):

```bash
GMAIL_MAILBOX=<parking mailbox address>
GMAIL_CLIENT_ID=<client ID>
GMAIL_CLIENT_SECRET=<client secret>
```

## 3. Approve the app (the mailbox owner, once)

From `backend/`, on the machine of the person who holds the mailbox password:

```bash
uv run --locked python scripts/gmail_authorize.py --register
```

A browser opens on Google's page. Sign in **to the parking mailbox**, allow **both** read and
send, and close the tab. The script:

- checks you approved with the parking mailbox (another account is refused),
- checks both permissions were granted,
- saves `GMAIL_REFRESH_TOKEN` in `backend/.env` (it prints only the last four characters),
- with `--register`, adds the mailbox as a channel account in the sample tenant, so the
  local worker polls it.

Then start the worker (`uv run --locked python -m deeco.worker`); it logs
`mailbox polling=True` and reads mail received after `CHANNEL_POLL_START_AT` (default: now).

For Azure, run it with `--print` instead and store the token in Key Vault (step 4).

## 4. Azure (staging and production)

Key Vault secrets, passed to the API and worker as environment variables:

| Key Vault secret | Environment variable |
| --- | --- |
| `gmail-client-id` | `GMAIL_CLIENT_ID` |
| `gmail-client-secret` | `GMAIL_CLIENT_SECRET` |
| `gmail-refresh-token` | `GMAIL_REFRESH_TOKEN` |

`GMAIL_MAILBOX` is not secret and can be a plain setting. Set `CHANNEL_POLL_START_AT` to the
go-live time, so older mail is never read. On staging both are Terraform variables
(`gmail_mailbox`, `channel_poll_start_at`), and the mailbox is added as a channel account once
with `python -m deeco.modules.channels.register_mailbox` inside the worker: see
`infra/README.md`, "Application secrets".

## Testing mode and go-live

With Workspace and an **Internal** app, none of this applies: no verification, no token expiry,
and a sending limit of about 2,000 emails a day. For **plain Gmail**:

- While the app is in **Testing**, Google **expires the refresh token after 7 days**. The
  worker then logs `gmail token refresh refused ... error=invalid_grant` and stops reading;
  run step 3 again. This is fine for development and staging, not for production.
- For production the app must be **published**, which needs **Google's verification**.
  Reading Gmail (`gmail.readonly`) is a *restricted* scope, so verification includes a
  security assessment by an approved assessor. It takes weeks and usually costs money:
  **start it well before go-live.**
- The alternative is to move the parking mailbox to Google Workspace: an "Internal" app needs
  no verification and its token does not expire. That is BeBee's decision.
- Sending limit for a plain Gmail account: about 500 emails a day. The monthly notices
  (US-20) are about one email per customer company.

## Revoking access

Signed in to the parking mailbox, open <https://myaccount.google.com/permissions> and remove
"BeBee Parking". The app stops reading and sending at once; run step 3 to approve it again.
Changing the mailbox password also revokes it.
