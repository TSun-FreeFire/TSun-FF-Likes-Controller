"""Username + password login for the MCP server.

The credentials are the website's own owner login (OWNER_USERNAME /
OWNER_PASSWORD) — the same pair used on the dashboard's /login page.
Remote agents send them as HTTP Basic Auth on every MCP request; this
module parses and checks them in constant time. It uses only the
standard library so it can be unit-tested without the MCP SDK.
"""
import base64
import binascii
import hmac


def parse_basic_auth(header_value):
    """Return (username, password) from an Authorization header, or None."""
    if not header_value:
        return None
    scheme, _, token = header_value.partition(" ")
    if scheme.lower() != "basic" or not token.strip():
        return None
    try:
        decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    username, sep, password = decoded.partition(":")
    if not sep:
        return None
    return username, password


def credentials_valid(header_value, expected_username, expected_password):
    """Constant-time check of a Basic Auth header against the owner login.

    Returns False (never raises) for missing/malformed headers and when
    the expected credentials are not configured.
    """
    if not expected_username or not expected_password:
        return False
    parsed = parse_basic_auth(header_value)
    if parsed is None:
        return False
    username, password = parsed
    user_ok = hmac.compare_digest(username.encode(), expected_username.encode())
    pass_ok = hmac.compare_digest(password.encode(), expected_password.encode())
    return user_ok and pass_ok
