"""Stub heavy/optional dependencies so the project's pure logic can be tested
with the standard library only (no network, no pip packages).

Install these modules into sys.modules *before* importing app/store/jobs.
Safe to call more than once.
"""
import sys
import types
from unittest.mock import MagicMock


def _module(name, attrs=None):
    mod = types.ModuleType(name)
    if attrs:
        for key, value in (attrs or {}).items():
            setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


def install_runtime_stubs():
    """Stub external/heavy dependencies but NOT store/jobs/protobuf modules,
    so the real store.py can be imported under test."""
    # --- flask -----------------------------------------------------------
    _module("flask", {
        "Flask": lambda import_name: MagicMock(),
        "Response": MagicMock(),
        "request": MagicMock(),
        "jsonify": MagicMock(),
        "send_from_directory": MagicMock(),
        "render_template": MagicMock(),
        "Blueprint": lambda *args, **kwargs: MagicMock(),
        "session": MagicMock(),
        "redirect": MagicMock(),
        "url_for": MagicMock(),
    })

    # --- Crypto (pycryptodome) ------------------------------------------
    crypto = _module("Crypto")
    cipher_pkg = _module("Crypto.Cipher", {"AES": MagicMock()})
    util_pkg = _module("Crypto.Util")
    padding = _module("Crypto.Util.Padding", {"pad": MagicMock()})
    crypto.Cipher = cipher_pkg
    crypto.Util = util_pkg
    util_pkg.Padding = padding

    # --- google.protobuf ------------------------------------------------
    google = _module("google")
    protobuf_pkg = _module("google.protobuf")
    json_format = _module("google.protobuf.json_format", {"MessageToJson": MagicMock()})
    google.protobuf = protobuf_pkg

    # --- aiohttp --------------------------------------------------------
    _module("aiohttp", {
        "ClientSession": MagicMock,
        "ClientTimeout": MagicMock,
        "TCPConnector": MagicMock,
        "ClientError": Exception,
    })

    # --- requests -------------------------------------------------------
    _module("requests", {"post": MagicMock(), "get": MagicMock(), "RequestException": Exception})

    # --- PyJWT ----------------------------------------------------------
    jwt_mod = _module("jwt", {"decode": MagicMock(return_value={"exp": 9999999999})})
    jwt_mod.exceptions = types.ModuleType("jwt.exceptions")

    # --- python-dotenv --------------------------------------------------
    _module("dotenv", {"load_dotenv": MagicMock(return_value=True)})

    # --- psycopg2 ---------------------------------------------------------
    psycopg2 = _module("psycopg2", {"Error": Exception, "connect": MagicMock()})
    ext = _module("psycopg2.extensions", {"parse_dsn": lambda dsn: {}})
    extras = _module("psycopg2.extras", {"Json": lambda o: o, "RealDictCursor": object})
    psycopg2.extensions = ext
    psycopg2.extras = extras

    # --- urllib3 ----------------------------------------------------------
    urllib3 = _module("urllib3", {"disable_warnings": MagicMock()})
    urllib3.exceptions = types.ModuleType("urllib3.exceptions")
    urllib3.exceptions.InsecureRequestWarning = Warning


def install_stubs():
    """Stub everything needed to import app.py (including store/jobs/pb2)."""
    install_runtime_stubs()
    sys.modules["store"] = MagicMock()
    sys.modules["jobs"] = MagicMock()
    for pb2 in ("like_pb2", "like_count_pb2", "uid_generator_pb2"):
        sys.modules[pb2] = MagicMock()


# Backwards-compatible alias.
install = install_stubs
