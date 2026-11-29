"""Native Voice Calls MCP server: provider-pluggable calling with strict webhook and allowlist security."""

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape as xml_escape

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from native_plugins.mcp_stdio import McpServer

E164 = re.compile(r"^\+[1-9][0-9]{6,14}$")
PROVIDERS = ("twilio", "telnyx", "vapi")


def normalise_e164(number):
    """Return a clean E.164 phone number or raise ValueError."""
    if not isinstance(number, str):
        raise ValueError("Phone number must be an E.164 string such as +15551234567.")
    cleaned = re.sub(r"[\s().-]", "", number.strip())
    if not E164.fullmatch(cleaned):
        raise ValueError("Phone number must be in E.164 format (for example +15551234567).")
    return cleaned


def parse_allowlist(raw):
    """Parse a comma-separated list of allowed E.164 phone numbers."""
    if not isinstance(raw, str) or not raw.strip():
        return set()
    allowed = set()
    for part in raw.split(","):
        part = part.strip()
        if part:
            allowed.add(normalise_e164(part))
    return allowed


def caller_allowed(caller, allowlist):
    """Fail-closed allowlist check: empty caller or empty allowlist is always rejected."""
    if not isinstance(caller, str) or not caller.strip():
        return False
    if not allowlist:
        return False
    try:
        target = normalise_e164(caller)
    except ValueError:
        return False
    return target in allowlist


def verify_twilio_signature(url, params, signature, auth_token):
    """Verify X-Twilio-Signature using HMAC-SHA1; refuses empty token or empty signature."""
    if not isinstance(auth_token, str) or not auth_token.strip():
        raise ValueError("Webhook verification requires a configured auth token.")
    if not isinstance(signature, str) or not signature.strip():
        return False
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return False
    data = url
    if isinstance(params, dict):
        for key in sorted(params):
            data += f"{key}{params[key]}"
    mac = hmac.new(auth_token.encode("utf8"), data.encode("utf8"), hashlib.sha1).digest()
    expected = base64.b64encode(mac).decode("ascii")
    return hmac.compare_digest(expected, signature.strip())


def verify_hmac_sha256(payload_bytes, signature, secret):
    """Verify generic HMAC-SHA256 webhook signature; refuses empty secret."""
    if not isinstance(secret, str) or not secret.strip():
        raise ValueError("Webhook verification requires a non-empty signing secret.")
    if not isinstance(signature, str) or not signature.strip():
        return False
    raw = payload_bytes.encode("utf8") if isinstance(payload_bytes, str) else bytes(payload_bytes)
    expected = hmac.new(secret.encode("utf8"), raw, hashlib.sha256).hexdigest()
    provided = signature.strip()
    if provided.startswith("sha256="):
        provided = provided[7:]
    return hmac.compare_digest(expected, provided.lower())


def _config(env=None):
    src = env if env is not None else os.environ
    provider = str(src.get("AW_VOICE_PROVIDER", "twilio")).strip().lower()
    if provider not in PROVIDERS:
        raise ValueError(f"Unsupported voice provider {provider!r}; choose twilio, telnyx or vapi.")
    return {
        "provider": provider,
        "account_id": str(src.get("AW_VOICE_ACCOUNT_ID", "")).strip(),
        "api_key": str(src.get("AW_VOICE_API_KEY", "")).strip(),
        "from_number": str(src.get("AW_VOICE_FROM_NUMBER", "")).strip(),
        "webhook_secret": str(src.get("AW_VOICE_WEBHOOK_SECRET", "")).strip(),
        "allowlist": parse_allowlist(src.get("AW_VOICE_ALLOWLIST", "")),
        "read_only": str(src.get("AW_VOICE_READ_ONLY", "")).strip().lower() in ("1", "true", "yes"),
    }


def _http_json(url, method="GET", headers=None, data=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.status, json.loads(resp.read(131072).decode("utf8", "replace"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Provider returned HTTP {exc.code}.") from None
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Provider request failed: {exc}") from None


def place_call(to_number, message, *, env=None, http_fn=_http_json):
    """Place an outbound voice call or spoken reminder through the configured provider."""
    cfg = _config(env)
    if cfg["read_only"]:
        raise ValueError("Voice calls are in read-only mode; turn off read-only in Settings, Plugins to place calls.")
    target = normalise_e164(to_number)
    if not caller_allowed(target, cfg["allowlist"]):
        raise ValueError("Recipient number is not in the configured allowlist.")
    if not cfg["api_key"]:
        raise ValueError("Voice provider API key or auth token is not configured.")
    sender = normalise_e164(cfg["from_number"])
    text = str(message or "").strip()[:1000]
    if not text:
        raise ValueError("Enter a spoken message for the call.")

    provider = cfg["provider"]
    if provider == "twilio":
        if not cfg["account_id"]:
            raise ValueError("Twilio Account SID is required.")
        twiml = f"<Response><Say>{xml_escape(text)}</Say></Response>"
        form = urllib.parse.urlencode({"To": target, "From": sender, "Twiml": twiml}).encode("utf8")
        auth = base64.b64encode(f"{cfg['account_id']}:{cfg['api_key']}".encode("utf8")).decode("ascii")
        url = f"https://api.twilio.com/2010-04-01/Accounts/{cfg['account_id']}/Calls.json"
        _, body = http_fn(
            url,
            method="POST",
            headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
            data=form,
        )
        return {"provider": "twilio", "call_id": body.get("sid", ""), "status": body.get("status", "queued"), "to": target}

    if provider == "telnyx":
        if not cfg["account_id"]:
            raise ValueError("Telnyx Connection ID is required.")
        payload = json.dumps({
            "connection_id": cfg["account_id"],
            "to": target,
            "from": sender,
            "client_state": base64.b64encode(text.encode("utf8")).decode("ascii"),
        }).encode("utf8")
        _, body = http_fn(
            "https://api.telnyx.com/v2/calls",
            method="POST",
            headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
            data=payload,
        )
        data = body.get("data") or {}
        return {"provider": "telnyx", "call_id": data.get("call_control_id", ""), "status": data.get("state", "queued"), "to": target}

    payload = json.dumps({
        "phoneNumberId": cfg["account_id"],
        "customer": {"number": target},
        "assistantOverrides": {"firstMessage": text},
    }).encode("utf8")
    _, body = http_fn(
        "https://api.vapi.ai/call/phone",
        method="POST",
        headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
        data=payload,
    )
    return {"provider": "vapi", "call_id": body.get("id", ""), "status": body.get("status", "queued"), "to": target}


def call_status(call_id, *, env=None, http_fn=_http_json):
    """Query status of a previously placed call."""
    cfg = _config(env)
    cid = str(call_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{4,128}", cid):
        raise ValueError("Enter a valid call ID.")
    if not cfg["api_key"]:
        raise ValueError("Voice provider API key or auth token is not configured.")
    provider = cfg["provider"]
    if provider == "twilio":
        if not cfg["account_id"]:
            raise ValueError("Twilio Account SID is required.")
        auth = base64.b64encode(f"{cfg['account_id']}:{cfg['api_key']}".encode("utf8")).decode("ascii")
        url = f"https://api.twilio.com/2010-04-01/Accounts/{cfg['account_id']}/Calls/{cid}.json"
        _, body = http_fn(url, headers={"Authorization": f"Basic {auth}"})
        return {"provider": "twilio", "call_id": cid, "status": body.get("status", ""), "duration": body.get("duration")}
    if provider == "telnyx":
        _, body = http_fn(
            f"https://api.telnyx.com/v2/calls/{cid}",
            headers={"Authorization": f"Bearer {cfg['api_key']}"},
        )
        data = body.get("data") or {}
        return {"provider": "telnyx", "call_id": cid, "status": data.get("state", "")}
    _, body = http_fn(
        f"https://api.vapi.ai/call/{cid}",
        headers={"Authorization": f"Bearer {cfg['api_key']}"},
    )
    return {"provider": "vapi", "call_id": cid, "status": body.get("status", "")}


def build_server(env=None):
    server = McpServer("workbench-voice", "1.0.0")

    server.tool(
        "place_call",
        "Place an outbound voice call with a spoken message to an allowlisted E.164 phone number.",
        {
            "type": "object",
            "properties": {
                "to": {"type": "string", "description": "Destination E.164 phone number (must be on allowlist)."},
                "message": {"type": "string", "description": "Spoken message (at most 1000 characters)."},
            },
            "required": ["to", "message"],
        },
        lambda args: place_call(args.get("to"), args.get("message"), env=env),
    )
    server.tool(
        "speak_reminder",
        "Call an allowlisted phone number and read a short reminder aloud.",
        {
            "type": "object",
            "properties": {
                "to": {"type": "string", "description": "Destination E.164 phone number."},
                "reminder": {"type": "string", "description": "Reminder text to speak."},
            },
            "required": ["to", "reminder"],
        },
        lambda args: place_call(args.get("to"), f"Reminder: {args.get('reminder', '')}", env=env),
    )
    server.tool(
        "call_status",
        "Check the current status of a placed call by call ID.",
        {
            "type": "object",
            "properties": {"call_id": {"type": "string", "description": "Provider call ID."}},
            "required": ["call_id"],
        },
        lambda args: call_status(args.get("call_id"), env=env),
    )
    server.tool(
        "verify_webhook",
        "Verify an incoming voice webhook signature and caller allowlist (fail-closed).",
        {
            "type": "object",
            "properties": {
                "caller": {"type": "string", "description": "Caller E.164 number."},
                "url": {"type": "string", "description": "Full webhook URL (for Twilio)."},
                "params": {"type": "object", "description": "Form parameters (for Twilio)."},
                "payload": {"type": "string", "description": "Raw request body (for HMAC-SHA256)."},
                "signature": {"type": "string", "description": "Signature header value."},
            },
            "required": ["caller", "signature"],
        },
        lambda args: _tool_verify(args, env=env),
    )
    return server


def _tool_verify(args, env=None):
    cfg = _config(env)
    allowed = caller_allowed(args.get("caller"), cfg["allowlist"])
    secret = cfg["webhook_secret"] or cfg["api_key"]
    if cfg["provider"] == "twilio":
        sig_ok = verify_twilio_signature(args.get("url", ""), args.get("params") or {}, args.get("signature", ""), secret)
    else:
        sig_ok = verify_hmac_sha256(args.get("payload", ""), args.get("signature", ""), secret)
    return {"verified": bool(allowed and sig_ok), "caller_allowed": allowed, "signature_valid": sig_ok}


if __name__ == "__main__":
    build_server().serve()
