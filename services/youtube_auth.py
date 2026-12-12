"""Secure OAuth 2.0 Desktop App authentication and DPAPI token storage for YouTube APIs."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import hashlib
import http.server
import json
import secrets
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from config.settings import AppConfig
from core.exceptions import YouTubeAuthError
from core.logger import get_logger

logger = get_logger("youtube_auth")

YOUTUBE_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
)

# Optional extra permission: needed only to upload caption files and post a comment on your own
# video. Asked for only when you choose "Allow captions & comments"; the basic sign-in is unchanged.
FORCE_SSL_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"

TOKEN_FILENAME = "youtube_token.dpapi"


@dataclass(frozen=True)
class OAuthClientConfig:
    """Google OAuth 2.0 Desktop App client configuration."""

    client_id: str
    client_secret: str
    auth_uri: str
    token_uri: str
    source_path: Path


# --- Windows DPAPI Encryption Helpers ---


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(raw_bytes: bytes) -> bytes:
    """Encrypt bytes using current Windows user's DPAPI."""
    if sys.platform != "win32":
        return base64.b64encode(raw_bytes)

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
    in_blob = _DATA_BLOB(len(raw_bytes), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "YouTubeAIStudioToken",
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    ):
        raise YouTubeAuthError("Windows DPAPI CryptProtectData failed while securing OAuth token.")

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(cipher_bytes: bytes) -> bytes:
    """Decrypt bytes using current Windows user's DPAPI."""
    if sys.platform != "win32":
        return base64.b64decode(cipher_bytes)

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = ctypes.create_string_buffer(cipher_bytes, len(cipher_bytes))
    in_blob = _DATA_BLOB(len(cipher_bytes), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    ):
        raise YouTubeAuthError("Windows DPAPI CryptUnprotectData failed. Re-authenticate YouTube OAuth.")

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


# --- Client Secrets Discovery ---


def find_client_secrets_file(config: AppConfig) -> Path | None:
    """Locate OAuth client secrets JSON inside the credentials directory."""
    if config.youtube_client_secrets_file:
        explicit = Path(config.youtube_client_secrets_file)
        if not explicit.is_absolute():
            candidate = config.credentials_dir / explicit
            if candidate.exists():
                return candidate
            candidate_root = config.base_dir / explicit
            if candidate_root.exists():
                return candidate_root
        elif explicit.exists():
            return explicit

    if not config.credentials_dir.exists():
        return None

    patterns = ("client_secret*.json", "client_secrets*.json", "*.json")
    for pat in patterns:
        for file_path in sorted(config.credentials_dir.glob(pat)):
            if file_path.is_file():
                try:
                    data = json.loads(file_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and ("installed" in data or "web" in data):
                        return file_path
                except (OSError, json.JSONDecodeError):
                    continue
    return None


def load_client_secrets(secrets_path: Path) -> OAuthClientConfig:
    """Parse Google OAuth 2.0 Desktop App client secret JSON safely."""
    if not secrets_path.exists():
        raise YouTubeAuthError(f"Client secrets file not found: {secrets_path}")
    try:
        raw = json.loads(secrets_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise YouTubeAuthError(f"Invalid client secrets JSON: {exc}") from exc

    block = raw.get("installed") or raw.get("web")
    if not isinstance(block, dict):
        raise YouTubeAuthError("Client secrets JSON must contain an 'installed' Desktop App section.")

    client_id = str(block.get("client_id") or "").strip()
    client_secret = str(block.get("client_secret") or "").strip()
    auth_uri = str(block.get("auth_uri") or "https://accounts.google.com/o/oauth2/auth").strip()
    token_uri = str(block.get("token_uri") or "https://oauth2.googleapis.com/token").strip()
    if not client_id:
        raise YouTubeAuthError("Client secrets JSON is missing 'client_id'.")

    return OAuthClientConfig(
        client_id=client_id,
        client_secret=client_secret,
        auth_uri=auth_uri,
        token_uri=token_uri,
        source_path=secrets_path,
    )


# --- Secure Token Persistence ---


def get_token_file_path(config: AppConfig) -> Path:
    """Return path to DPAPI-encrypted token store inside credentials/."""
    return config.credentials_dir / TOKEN_FILENAME


def save_tokens(config: AppConfig, token_data: dict[str, Any]) -> Path:
    """Encrypt and save OAuth token dictionary to credentials/youtube_token.dpapi."""
    config.credentials_dir.mkdir(parents=True, exist_ok=True)
    token_path = get_token_file_path(config)
    payload = json.dumps(token_data, ensure_ascii=False).encode("utf-8")
    encrypted = _dpapi_protect(payload)
    token_path.write_bytes(encrypted)
    logger.info(
        "Saved encrypted YouTube OAuth token",
        extra={"context": {"token_path": str(token_path), "has_refresh": bool(token_data.get("refresh_token"))}},
    )
    return token_path


def load_tokens(config: AppConfig) -> dict[str, Any] | None:
    """Load and decrypt stored OAuth tokens, returning None if absent."""
    token_path = get_token_file_path(config)
    if not token_path.exists():
        return None
    try:
        decrypted = _dpapi_unprotect(token_path.read_bytes())
        data = json.loads(decrypted.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise YouTubeAuthError(f"Failed to read encrypted token store: {exc}") from exc


def clear_tokens(config: AppConfig, revoke_remote: bool = True) -> bool:
    """Optionally revoke token remotely and delete local encrypted token file."""
    token_path = get_token_file_path(config)
    if revoke_remote and token_path.exists():
        try:
            tokens = load_tokens(config)
            rev_token = (tokens or {}).get("refresh_token") or (tokens or {}).get("access_token")
            if rev_token:
                requests.post(
                    "https://oauth2.googleapis.com/revoke",
                    params={"token": rev_token},
                    timeout=8,
                )
        except Exception:  # noqa: BLE001
            pass

    if token_path.exists():
        token_path.unlink(missing_ok=True)
        logger.info("Cleared local encrypted YouTube OAuth token")
        return True
    return False


def has_scope(config: AppConfig, scope: str) -> bool:
    """True when the stored YouTube sign-in includes ``scope``."""
    try:
        data = load_tokens(config) or {}
    except YouTubeAuthError:
        return False
    return scope in str(data.get("scope") or "").split()


def get_auth_status(config: AppConfig) -> dict[str, Any]:
    """Summarize credentials & token readiness without exposing secrets."""
    secrets_path = find_client_secrets_file(config)
    token_path = get_token_file_path(config)
    has_token = token_path.exists()
    expires_at = None
    scopes: list[str] = []
    if has_token:
        try:
            data = load_tokens(config) or {}
            expires_at = data.get("expires_at")
            scopes = str(data.get("scope") or "").split()
        except YouTubeAuthError:
            has_token = False

    return {
        "credentials_dir": str(config.credentials_dir),
        "client_secrets_found": secrets_path is not None,
        "client_secrets_filename": secrets_path.name if secrets_path else "",
        "authenticated": has_token,
        "token_file": token_path.name if has_token else "",
        "expires_at": expires_at,
        "scopes": scopes,
    }


# --- PKCE + Desktop App Loopback Flow ---


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _exchange_code_for_tokens(
    client: OAuthClientConfig,
    code: str,
    redirect_uri: str,
    code_verifier: str,
) -> dict[str, Any]:
    payload = {
        "client_id": client.client_id,
        "client_secret": client.client_secret,
        "code": code,
        "code_verifier": code_verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    try:
        resp = requests.post(client.token_uri, data=payload, timeout=20)
        resp.raise_for_status()
        token_json = resp.json()
    except requests.RequestException as exc:
        raise YouTubeAuthError(f"OAuth token exchange failed: {exc}") from exc

    if "access_token" not in token_json:
        raise YouTubeAuthError("OAuth token response missing 'access_token'.")

    expires_in = int(token_json.get("expires_in", 3600))
    token_json["expires_at"] = int(time.time()) + expires_in
    return token_json


def refresh_access_token(config: AppConfig, tokens: dict[str, Any]) -> dict[str, Any]:
    """Refresh an expired access_token using stored refresh_token and client secret."""
    refresh_token = str(tokens.get("refresh_token") or "").strip()
    if not refresh_token:
        raise YouTubeAuthError("No refresh_token available. Please re-authenticate YouTube OAuth.")

    secrets_path = find_client_secrets_file(config)
    if not secrets_path:
        raise YouTubeAuthError("Client secrets JSON missing from credentials/ directory.")
    client = load_client_secrets(secrets_path)

    payload = {
        "client_id": client.client_id,
        "client_secret": client.client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    try:
        resp = requests.post(client.token_uri, data=payload, timeout=20)
        resp.raise_for_status()
        refreshed = resp.json()
    except requests.RequestException as exc:
        raise YouTubeAuthError(f"Failed to refresh OAuth access token: {exc}") from exc

    merged = {
        **tokens,
        **refreshed,
        "refresh_token": refreshed.get("refresh_token") or refresh_token,
        "expires_at": int(time.time()) + int(refreshed.get("expires_in", 3600)),
    }
    save_tokens(config, merged)
    logger.info("Refreshed YouTube OAuth access token")
    return merged


def get_valid_access_token(config: AppConfig) -> str:
    """Return a valid OAuth access_token, refreshing via DPAPI store if expired."""
    tokens = load_tokens(config)
    if not tokens or not tokens.get("access_token"):
        raise YouTubeAuthError(
            "YouTube account is not authenticated. Connect OAuth 2.0 in YouTube Publishing first."
        )

    expires_at = int(tokens.get("expires_at") or 0)
    if time.time() >= (expires_at - 120):
        tokens = refresh_access_token(config, tokens)

    return str(tokens["access_token"])


def authenticate_desktop_app(
    config: AppConfig, timeout_seconds: int = 180, include_captions_scope: bool | None = None
) -> dict[str, Any]:
    """Run OAuth 2.0 Desktop App PKCE loopback flow and store DPAPI-encrypted tokens.

    include_captions_scope: also ask for the caption/comment permission. None keeps whatever the
    current sign-in already has, so reconnecting never silently removes it.
    """
    if include_captions_scope is None:
        include_captions_scope = has_scope(config, FORCE_SSL_SCOPE)
    scopes = YOUTUBE_SCOPES + ((FORCE_SSL_SCOPE,) if include_captions_scope else ())
    secrets_path = find_client_secrets_file(config)
    if not secrets_path:
        raise YouTubeAuthError(
            f"No OAuth Desktop client_secret JSON found in '{config.credentials_dir}'."
        )
    client = load_client_secrets(secrets_path)
    verifier, challenge = _generate_pkce_pair()
    csrf_state = secrets.token_urlsafe(24)

    result_box: dict[str, str] = {}
    done_event = threading.Event()

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            if "error" in params:
                result_box["error"] = params["error"][0]
            elif "code" in params:
                result_box["code"] = params["code"][0]
                result_box["state"] = (params.get("state") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h3>YouTube AI Studio OAuth complete. You may close this tab.</h3></body></html>"
            )
            done_event.set()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = int(server.server_address[1])
    redirect_uri = f"http://127.0.0.1:{port}"

    auth_params = {
        "client_id": client.client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "access_type": "offline",
        "prompt": "consent",
        "state": csrf_state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{client.auth_uri}?{urlencode(auth_params)}"

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Started OAuth 2.0 loopback listener", extra={"context": {"port": port}})

    try:
        webbrowser.open(auth_url, new=1, autoraise=True)
        if not done_event.wait(timeout=timeout_seconds):
            raise YouTubeAuthError("Timed out waiting for OAuth browser authorization.")
    finally:
        server.shutdown()
        server.server_close()

    if "error" in result_box:
        raise YouTubeAuthError(f"OAuth authorization denied: {result_box['error']}")
    if result_box.get("state") != csrf_state:
        raise YouTubeAuthError("OAuth state mismatch (CSRF validation failed).")
    code = result_box.get("code")
    if not code:
        raise YouTubeAuthError("Authorization code not received from Google OAuth.")

    token_data = _exchange_code_for_tokens(client, code, redirect_uri, verifier)
    save_tokens(config, token_data)
    return token_data
