"""Settings loaded from environment variables / .env."""

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# BUILD_PLAN 8.5/8.6: pydantic-settings' own `env_file=".env"` parsing below
# populates `Settings`, but doesn't write into `os.environ` - and Pipecat's
# telephony transport builder reads TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN via
# `os.getenv(...)` directly (see pipecat.runner.utils._create_telephony_transport),
# not through this module. Without this, a real Twilio call would get empty
# credentials there and TwilioFrameSerializer.__init__ raises immediately.
# Never overrides a variable already set in the real environment (e.g. a
# production host injecting its own env vars) - load_dotenv()'s default.
load_dotenv()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    sarvam_api_key: str

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""

    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_business_account_id: str = ""
    whatsapp_verify_token: str = ""

    google_service_account_json: str = ""
    google_calendar_id: str = ""

    dev_caller_phone: str = ""

    public_base_url: str = ""
    dashboard_password: str = ""
    daily_budget_inr: int = 50


def get_settings() -> Settings:
    return Settings()
