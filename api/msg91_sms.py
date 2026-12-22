import logging
import re

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

MSG91_FLOW_URL = "https://control.msg91.com/api/v5/flow"


class MSG91SendError(Exception):
    """Raised when MSG91 cannot accept an OTP SMS request."""


def send_login_otp(phone: str, code: str) -> None:
    authkey = str(getattr(settings, "MSG91_AUTHKEY", "") or "").strip()
    flow_id = str(
        getattr(settings, "MSG91_FLOW_ID", "") or ""
    ).strip()
    variable_name = str(
        getattr(settings, "MSG91_OTP_VARIABLE_NAME", "OTP") or "OTP"
    ).strip()

    if not authkey or not flow_id:
        raise MSG91SendError("MSG91 SMS configuration is incomplete.")

    if not re.fullmatch(r"\d{10}", str(phone)):
        raise MSG91SendError("A valid 10-digit mobile number is required.")

    if not re.fullmatch(r"\d{6}", str(code)):
        raise MSG91SendError("A valid 6-digit OTP is required.")

    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,49}", variable_name):
        raise MSG91SendError("MSG91 template variable name is invalid.")

    payload = {
        "template_id": flow_id,
        "short_url": "0",
        "recipients": [
            {
                "mobiles": f"91{phone}",
                variable_name: str(code),
            }
        ],
    }

    try:
        response = requests.post(
            MSG91_FLOW_URL,
            headers={
                "accept": "application/json",
                "authkey": authkey,
                "content-type": "application/json",
            },
            json=payload,
            timeout=(3, 10),
        )
    except requests.RequestException as exc:
        logger.warning(
            "MSG91 OTP request failed (%s).",
            type(exc).__name__,
        )
        raise MSG91SendError(
            "MSG91 service could not be reached."
        ) from exc

    try:
        result = response.json()
    except ValueError:
        result = {}

    if (
        not response.ok
        or not isinstance(result, dict)
        or result.get("type") != "success"
    ):
        logger.warning(
            "MSG91 did not accept OTP request "
            "(HTTP %s, response type %s).",
            response.status_code,
            result.get("type", "unknown")
            if isinstance(result, dict)
            else "unknown",
        )
        raise MSG91SendError(
            "MSG91 did not accept the OTP SMS request."
        )




