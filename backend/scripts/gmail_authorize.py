"""One-time Gmail sign-in for the parking mailbox (#41): gets the refresh token the app uses.

The person who holds the mailbox's password runs this on their own machine. It opens
Google's consent page in the browser; they sign in to the parking mailbox there and allow
"read" and "send" (nothing else). The password is typed into Google only: this script
and the app never see it.

Before running, put these in backend/.env (from the Google Cloud OAuth client, type
"Desktop app"; see docs/gmail-setup.md):

    GMAIL_MAILBOX=<the parking mailbox address>
    GMAIL_CLIENT_ID=<client id>
    GMAIL_CLIENT_SECRET=<client secret>

Then, from backend/:

    uv run --locked python scripts/gmail_authorize.py              # saves the token in .env
    uv run --locked python scripts/gmail_authorize.py --register   # and adds the mailbox locally
    uv run --locked python scripts/gmail_authorize.py --print      # prints it, for Key Vault

The token is checked against GMAIL_MAILBOX: approving with another Google account is
refused. To revoke it later, remove the app at https://myaccount.google.com/permissions
while signed in to the mailbox.
"""

import argparse
import base64
import hashlib
import http.server
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path

import httpx

from deeco.core.config import Settings
from deeco.modules.channels.adapters.gmail_http import API_URL, SCOPES, TOKEN_URL

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
TIMEOUT_SECONDS = 300

sys.stdout.reconfigure(encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--print", action="store_true", help="print the token instead of saving it")
    parser.add_argument(
        "--register",
        action="store_true",
        help="add the mailbox as a channel account in the sample tenant (local only)",
    )
    args = parser.parse_args()

    settings = Settings()
    missing = [
        name
        for name, value in (
            ("GMAIL_MAILBOX", settings.gmail_mailbox),
            ("GMAIL_CLIENT_ID", settings.gmail_client_id),
            ("GMAIL_CLIENT_SECRET", settings.gmail_client_secret),
        )
        if not value
    ]
    if missing:
        sys.exit(f"Set {', '.join(missing)} in backend/.env first (see the top of this script).")
    assert settings.gmail_mailbox and settings.gmail_client_id and settings.gmail_client_secret
    mailbox = settings.gmail_mailbox.strip().lower()
    client_secret = settings.gmail_client_secret.get_secret_value()

    code, redirect_uri, verifier = _consent(settings.gmail_client_id, mailbox)
    with httpx.Client(timeout=30) as http:
        response = http.post(
            TOKEN_URL,
            data={
                "client_id": settings.gmail_client_id,
                "client_secret": client_secret,
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
        )
        if response.status_code != 200:
            sys.exit(
                f"Google refused the sign-in code (HTTP {response.status_code}). Run it again."
            )
        tokens = response.json()
        granted = set(tokens.get("scope", "").split())
        if not set(SCOPES) <= granted:
            sys.exit(
                "Both permissions are needed: read and send. Run it again and tick both boxes."
            )
        if "refresh_token" not in tokens:
            sys.exit("Google sent no refresh token. Remove the app's access and run it again.")
        profile = http.get(
            f"{API_URL}/profile", headers={"Authorization": f"Bearer {tokens['access_token']}"}
        )
        signed_in = profile.json().get("emailAddress", "").strip().lower()
        if signed_in != mailbox:
            sys.exit(
                f"You approved with {signed_in or 'another account'}, not {mailbox}. "
                "Sign in to the parking mailbox and run it again."
            )

    token = tokens["refresh_token"]
    if args.print:
        print("\nRefresh token for Key Vault (treat it like a password):\n")
        print(token)
    else:
        _save_env("GMAIL_REFRESH_TOKEN", token)
        print(f"\nSaved GMAIL_REFRESH_TOKEN in {ENV_FILE} (ends …{token[-4:]}).")
    if args.register:
        _register(mailbox)
    print(f"Done: the app can read and send as {mailbox}. Start the worker to poll it.")
    return 0


def _consent(client_id: str, mailbox: str) -> tuple[str, str, str]:
    """Open Google's consent page; wait for the redirect back to a local port."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    state = secrets.token_urlsafe(24)
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server's name)
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if query.get("state") != state:
                self.send_error(400, "Unexpected request")
                return
            result.update(query)
            ok = "code" in query
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            message = (
                "Signed in. You can close this tab and go back to the terminal."
                if ok
                else "The sign-in was cancelled. You can close this tab."
            )
            self.wfile.write(f"<p style='font:16px sans-serif'>{message}</p>".encode())
            threading.Thread(target=server.shutdown, daemon=True).start()

        def log_message(self, *args) -> None:  # keep codes out of the terminal
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/"
    url = f"{AUTH_URL}?" + urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "login_hint": mailbox,
            "state": state,
            "code_challenge": challenge.decode(),
            "code_challenge_method": "S256",
        }
    )
    print(f"Opening Google sign-in for {mailbox}. If no browser opens, visit:\n\n{url}\n")
    webbrowser.open(url)
    timer = threading.Timer(TIMEOUT_SECONDS, server.shutdown)
    timer.start()
    server.serve_forever()
    timer.cancel()
    server.server_close()
    if "code" not in result:
        sys.exit(f"No sign-in ({result.get('error', 'timed out')}).")
    return result["code"], redirect_uri, verifier


def _save_env(name: str, value: str) -> None:
    """Set `name` in backend/.env (gitignored), replacing an earlier value."""
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    lines = [line for line in lines if not line.startswith(f"{name}=")]
    lines.append(f"{name}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _register(mailbox: str) -> None:
    """Local only: the poller reads active channel accounts, so add the mailbox once."""
    from sqlalchemy.orm import Session

    from deeco.core.database import build_engine
    from deeco.core.tenancy import set_tenant
    from deeco.modules.channels import service
    from deeco.shared.seed import BEBEE_TENANT_ID

    engine = build_engine(Settings().database_url)
    with Session(engine) as session:
        set_tenant(session, BEBEE_TENANT_ID)
        if service.find_channel_account(session, "email", mailbox):
            print(f"{mailbox} is already a channel account.")
            return
        service.create_channel_account(
            session,
            BEBEE_TENANT_ID,
            channel="email",
            external_id=mailbox,
            display_name="BeBee parking",
            secret_ref="gmail-parking",
            actor="system",
        )
        print(f"Added {mailbox} as a channel account in the sample tenant.")


if __name__ == "__main__":
    raise SystemExit(main())
