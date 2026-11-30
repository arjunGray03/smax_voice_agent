"""
Twilio helper — initiates outbound calls.
"""
from twilio.rest import Client

from app.config import settings


def get_twilio_client() -> Client:
    return Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)


def hangup_call(call_sid: str) -> None:
    """End a call immediately via Twilio REST API."""
    client = get_twilio_client()
    client.calls(call_sid).update(status="completed")


def initiate_outbound_call(to_number: str, twiml_url: str, record: bool = True) -> str:
    """
    Place an outbound call to `to_number`.
    Twilio will fetch TwiML from `twiml_url` when the call connects.
    Returns the call SID.
    """
    client = get_twilio_client()
    kwargs: dict = {
        "to": to_number,
        "from_": settings.TWILIO_PHONE_NUMBER,
        "url": twiml_url,
    }
    if record:
        recording_callback = settings.BASE_URL.rstrip("/") + "/calls/outbound/recording/callback"
        kwargs["record"] = True
        kwargs["recording_status_callback"] = recording_callback
        kwargs["recording_status_callback_method"] = "POST"
    call = client.calls.create(**kwargs)
    return call.sid
