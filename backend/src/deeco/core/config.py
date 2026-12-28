import uuid
from datetime import datetime, time
from decimal import Decimal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "DeeCo Initiatives"
    # Safe default: only APP_ENV=local enables the development sign-in stub.
    app_env: str = "production"
    database_url: str = "sqlite:///./deeco.db"
    # Folder with the exported frontend. Set in the container image; unset when developing.
    static_dir: str | None = None
    # Commit the image was built from, set at build time (Dockerfile ARG APP_VERSION) and
    # reported by /health/ready so a deploy can confirm which build is serving.
    app_version: str = "dev"

    # Staff sign-in (#19, modules/platform). Outside APP_ENV=local, staff sign in with Google
    # (and later Microsoft Entra) and get a signed session cookie. Secrets come from Key
    # Vault in Azure and `.env` locally; they are never logged.
    # Key that signs the session cookie; the previous key still verifies cookies while a
    # rotation runs (set the old key here, a new one above, then drop it after a session
    # lifetime). Without a key nobody can sign in.
    auth_session_key: SecretStr | None = None
    auth_session_previous_key: SecretStr | None = None
    auth_session_hours: int = 8
    # The tenant whose allowed list is used until #20 brings tenant context: BeBee's seed
    # tenant in staging. Unset means nobody can sign in.
    auth_staff_tenant_id: uuid.UUID | None = None
    # Google OAuth client (web application) in the Google Cloud console. Unset turns Google
    # sign-in off. Redirect URI: <APP_BASE_URL>/api/v1/auth/callback/google.
    auth_google_client_id: str | None = None
    auth_google_client_secret: SecretStr | None = None
    # Staging only, for testing before sign-in is set up: a request with no valid session
    # acts as a fixed "Staging tester". Only safe while the staging address answers listed IP
    # addresses alone (infra `api_allowed_ip_ranges`). Any other APP_ENV refuses to start.
    staging_test_user: bool = False

    # Mailbox polling (#41, US-01). The start time applies to an account's first run only;
    # set it to go-live so older mail is never read.
    channel_poll_interval_seconds: int = 10
    channel_poll_overlap_minutes: int = 10
    channel_poll_batch_size: int = 50
    channel_poll_start_at: datetime | None = None

    # Stale request reminders (US-18): how often the worker checks, and the quiet period at
    # night (local time, `reminder_utc_offset_hours`; Vietnam is UTC+7) when none are sent.
    # Equal start and end turn the quiet period off. The times before a reminder are set per
    # tenant and request type in the app (`request_reminder_settings`).
    reminder_check_interval_seconds: int = 300
    reminder_quiet_start: time = time(20, 0)
    reminder_quiet_end: time = time(7, 0)
    reminder_utc_offset_hours: int = 7
    # Parking's daily pass (US-09, US-12 contract): ended allocations are processed and
    # unconfirmed holds expire. Idempotent, so it runs hourly until the job queue (#21).
    parking_daily_interval_seconds: int = 3600
    # DC-41: the AI's reply (acknowledge, or the question for missing details) goes to the
    # customer without staff review; staff still approve the allocation and every other
    # change. False brings back staff sending every reply.
    auto_send_ai_replies: bool = True
    # The staff app's address, for links in staff emails (https://parking.example.com).
    app_base_url: str | None = None

    # BeBee's accounting staff, who get and settle escalated fee disputes (US-15);
    # until Platform has roles (CONFIRM(#55, Di)) they are listed by email, comma-separated,
    # for example BILLING_ACCOUNTING_EMAILS=ketoan@bebee.example,an@bebee.example.
    billing_accounting_emails: str = ""
    # Corrected payment notices (US-14): any staff user may approve one.
    # Whoever proposed a correction may also approve it (BeBee may turn this off later)...
    billing_correction_self_approval: bool = True
    # ...except when the total changes by this many VND or more (more or less): then a
    # second staff user approves.
    billing_correction_second_approver_from: int = 2_000_000
    # Payment notices (US-20): how many notices "Approve and send all ready" may send in 24
    # hours, billing's share of the parking mailbox's Gmail limit (400, Ti, 28 Nov 2026;
    # DC-61 decision 10). A batch also stops when Gmail refuses more mail.
    billing_daily_send_limit: int = 400
    # VAT rate applied to parking allocation fees, in percent (integer, e.g. 10 → 10%).
    # Card-replacement fees keep Parking's own VAT rate (CARD_FEE_VAT_PERCENT).
    # Set BILLING_VAT_PERCENT to override without touching the code.
    billing_vat_percent: int = 10

    # The parking mailbox in Gmail (#41): OAuth for that one account, read and send only.
    # Client id and secret belong to the Google Cloud OAuth client; the refresh token comes
    # from `scripts/gmail_authorize.py` (the mailbox owner signs in once). Key Vault in
    # Azure, `.env` locally; never logged. The mailbox password is never used or stored.
    gmail_mailbox: str | None = None
    gmail_client_id: str | None = None
    gmail_client_secret: SecretStr | None = None
    gmail_refresh_token: SecretStr | None = None

    @model_validator(mode="after")
    def _staging_test_user_only_in_staging(self) -> "Settings":
        if self.staging_test_user and self.app_env != "staging":
            raise ValueError("STAGING_TEST_USER may only be set with APP_ENV=staging.")
        return self

    gmail_timeout_seconds: float = 30.0

    # Claude calls through `modules/channels/llm.py` (#41). The key comes from Key Vault in
    # Azure and from `.env` locally; it is never logged. `MOCK_LLM=1` answers from a local
    # rule-based mock, for tests and local work without a key.
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-haiku-5-5"
    # Per-task override, for example LLM_MODEL_ANALYZE_REQUEST=claude-sonnet-5-5.
    llm_model_analyze_request: str | None = None
    llm_model_draft_reply: str | None = None
    # The staff help assistant (DC-85); empty uses `llm_model`.
    llm_model_answer_help: str | None = None
    # Reading a customer's attached image or PDF (US-32 #99); empty uses `llm_model`. A
    # file takes longer to read than an email, so it has its own timeout.
    llm_model_read_attachment: str | None = None
    llm_timeout_read_attachment_seconds: float = 90.0
    # Help questions that may reach the AI per staff user per day (DC-85); questions the
    # saved answers cover do not count.
    help_questions_per_day: int = 30
    llm_timeout_seconds: float = 30.0
    # Office spaces (DC-76): finding the rooms on a floor plan image. Reading a plan needs a
    # stronger model and more time than labelling an email; it runs only when staff press
    # "Detect rooms".
    llm_model_detect_rooms: str = "claude-opus-5-5"
    llm_timeout_detect_rooms_seconds: float = 120.0
    # Office spaces: the floor area one seat needs, to suggest a room's max seats from its
    # area when no desks are drawn on the plan (seats = area ÷ this, rounded down). Staff
    # always confirm the number. 2 is BeBee's figure (3 Dec 2026).
    offices_m2_per_seat: Decimal = Field(default=Decimal("2"), gt=0, le=100)
    # Attempts per call for timeouts, rate limits and server errors.
    llm_max_attempts: int = 3
    mock_llm: bool = False

    # Invoice PDFs (US-20): fixed BeBee billing entity and bank info, attached to payment
    # notices as the PAYMENT REQUEST invoice. Values from the real BeBee template; override
    # via BILLING_INVOICE_* environment variables on the server if ever needed.
    billing_invoice_issuer_name: str = "CONG TY TNHH THUONG MAI-DICH VU CHAU KHANH NGUYEN"
    billing_invoice_issuer_address: str = (
        "138 Nam Kỳ Khởi Nghĩa, Phường Sài Gòn, Thành phố Hồ Chí Minh, Việt Nam."
    )
    billing_invoice_issuer_city: str = "Hồ Chí Minh"
    billing_invoice_issuer_tax: str = "0304114520"
    billing_invoice_bank_name: str = (
        "Vietnam Technological and Commercial Joint Stock Bank (Techcombank)"
        " - Thang Loi Ho Chi Minh Branch"
    )
    billing_invoice_bank_account: str = "138187"
    billing_invoice_payee_name: str = "CONG TY TNHH THUONG MAI-DICH VU CHAU KHANH NGUYEN"
    billing_invoice_reg_footer: str = (
        "Company Registration No: 0304114520. 138 Nam Kỳ Khởi Nghĩa, Phường Sài Gòn,"
        " Thành phố Hồ Chí Minh, Việt Nam., Hồ Chí Minh."
    )
