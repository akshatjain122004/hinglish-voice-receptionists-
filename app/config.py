"""Settings loaded from environment variables / .env."""

import os

from pydantic_settings import BaseSettings, SettingsConfigDict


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
    settings = Settings()
    # BUILD_PLAN 8.5/8.6: Pipecat's telephony transport builder reads
    # TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN via os.getenv(...) directly (see
    # pipecat.runner.utils._create_telephony_transport), not through this
    # module - a real Twilio call would otherwise get empty credentials
    # there and TwilioFrameSerializer.__init__ raises immediately. Scoped to
    # just these two keys (not a blanket load_dotenv()) so every other
    # setting - public_base_url included - keeps re-reading .env fresh on
    # every call, the way get_settings() already worked.
    os.environ["TWILIO_ACCOUNT_SID"] = settings.twilio_account_sid
    os.environ["TWILIO_AUTH_TOKEN"] = settings.twilio_auth_token
    return settings
