"""Submit data/whatsapp_templates.yaml to Meta for review (BUILD_PLAN 6.2).

Usage:
    python scripts/submit_whatsapp_templates.py

Each template is a real, mostly-irreversible action on the clinic's
WhatsApp Business Account: once PENDING, it can't be edited, only deleted
and resubmitted under a new name (immediately for a validation rejection,
but Meta imposes a waiting period after repeated review rejections). Run
this deliberately, not as part of any automated setup — e.g. again if
data/clinic.yaml's placeholder name is replaced before the real pilot goes
live, since the clinic name is literal text baked into the approved body.
"""

from __future__ import annotations

import httpx
import yaml

from app.config import get_settings

TEMPLATES_PATH = "data/whatsapp_templates.yaml"
GRAPH_API_VERSION = "v21.0"


def submit_all() -> None:
    settings = get_settings()
    with open(TEMPLATES_PATH, encoding="utf-8") as f:
        templates = yaml.safe_load(f.read())

    with httpx.Client(timeout=20.0) as client:
        for name, spec in templates.items():
            payload = {
                "name": name,
                "category": spec["category"],
                "language": spec["language"],
                "components": [
                    {
                        "type": "BODY",
                        "text": spec["body"],
                        "example": {"body_text": [spec["example_params"]]},
                    }
                ],
            }
            response = client.post(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/"
                f"{settings.whatsapp_business_account_id}/message_templates",
                headers={"Authorization": f"Bearer {settings.whatsapp_token}"},
                json=payload,
            )
            print(name, "->", response.status_code, response.json())


if __name__ == "__main__":  # pragma: no cover - live, paid-account script
    submit_all()
