# Telephony: from a Twilio trial number to a real Indian number

BUILD_PLAN Phase 8 (`8.1`-`8.7`) builds the real-phone-call path against **Twilio**,
because that's the account already set up in Phase 0.4 and it's the best-documented
option for development. The pilot (Phase 10) needs a real Indian number registered to
the clinic, which Twilio's trial account can't provide cheaply — this doc is the path
from one to the other.

## Why not stay on Twilio for the pilot

- A Twilio number isn't an Indian local number by default, and buying/porting one
  into India involves its own regulatory approval process on top of the trial
  restrictions already noted in Phase 0.4 (verified-caller limits, a paid upgrade
  needed just to buy a number).
- Indian callers dialling a non-Indian number pay international rates - a real
  problem for a dental clinic's patients, not just a dev-convenience issue.
- The code itself doesn't change for this move: `app/server.py`'s `/twilio/voice` and
  `/ws/twilio` routes, `app/twilio_webhook.py` and `app/twilio_calls.py` are all named
  after Twilio because that's today's provider, but Pipecat's
  `parse_telephony_websocket` (which `create_transport` already uses) auto-detects
  Telnyx, Plivo and Exotel the same way it detects Twilio. Moving providers is new
  routes/webhook-signature logic per provider, not a pipeline rewrite.

## Candidate Indian providers

**Plivo** and **Exotel** are the two commonly used for this (both are already named in
`docs/BUILD_PLAN.md`'s Phase 8/10 notes). Either works with Pipecat's existing
telephony support. Compare current pricing and ease of KYC before picking one - this
doc doesn't recommend one over the other, since that depends on whatever their terms
look like when you actually sign up.

## KYC: what to expect

Indian cloud-telephony numbers require business KYC before they go live - this is a
regulatory requirement (telecom/DLT rules), not just the provider being cautious.
Expect to need, under the **clinic's own business identity**, not a personal account:

- Proof the business exists: a Certificate of Incorporation, GST registration
  certificate, or (for a smaller/unregistered practice) a Shop & Establishment licence
  or equivalent trade licence.
- Proof of business address (matching what's in `data/clinic.yaml`).
- The business PAN, and the authorized signatory's own ID proof (PAN/Aadhaar/
  passport) - whoever at the clinic is allowed to sign for the account.
- A declared use case ("inbound/outbound voice for appointment booking"), since some
  Indian voice/SMS use cases need separate DLT entity/header registration.

Treat the list above as the general shape, not a final checklist - confirm the exact
current requirements on the provider's own KYC page when you actually apply, since
telecom KYC rules do change.

## Why it has to be registered under the clinic, not under this project

The number, the KYC, and the account all need to belong to **the clinic**, for the
same reason Phase 10.5 already requires the clinic owner's written sign-off on data
retention: the clinic is the business actually answering patient calls and storing
their phone numbers/transcripts, and it needs to be the account of record for billing,
compliance and (if it's ever needed) regulatory contact - not a developer's personal
Plivo/Exotel account that happens to run this bot.

## Migration checklist (when the pilot clinic is ready)

1. Clinic completes KYC with the chosen provider (Plivo or Exotel), under its own
   business identity.
2. Add the provider's credentials to `.env` (new settings fields, following the same
   pattern as `twilio_account_sid`/`twilio_auth_token` in `app/config.py`).
3. Add that provider's voice-webhook route and signature check (mirroring
   `app/twilio_webhook.py`'s split of pure logic from the FastAPI route), and register
   its transport key with `create_transport` the same way `app/voice_bot.py`'s `bot()`
   already registers `"twilio"`.
4. Point the new number's voice webhook at the deployed app (Phase 9's tunnel/HTTPS
   front, not the Phase 6 dev tunnel).
5. Re-run the Phase 8 manual checks (10 real calls, human-forward, after-hours
   message) against the new number before treating it as the pilot's real line.
