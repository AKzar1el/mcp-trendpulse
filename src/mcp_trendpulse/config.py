import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from dotenv import load_dotenv


logger = logging.getLogger(__name__)
DEFAULT_GOOGLE_NEWS_LANGUAGE = "en"
DEFAULT_GOOGLE_NEWS_COUNTRY = "US"
GOOGLE_NEWS_MAX_RESULTS = 100
GOOGLE_TRENDS_MAX_RESULTS = 100
DEFAULT_GOOGLE_TRENDS_DELAY = 2.0
DEFAULT_BROWSER_SANDBOX = False
DEFAULT_HTTP_PATH = "/mcp"
DEFAULT_HTTP_ALLOWED_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")
DEFAULT_HTTP_ALLOWED_ORIGINS = (
    "http://127.0.0.1:*",
    "http://localhost:*",
    "http://[::1]:*",
)
DEFAULT_AUTH_MODE = "disabled"
CLERK_OAUTH_SCOPES = ("openid", "profile", "email", "offline_access")
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class RemoteHttpSettings:
    """Configuration for the dedicated remote Streamable HTTP entry point."""

    path: str
    allowed_hosts: tuple[str, ...]
    allowed_origins: tuple[str, ...]


@dataclass(frozen=True)
class RemoteAuthSettings:
    """Authentication configuration for the hosted remote MCP."""

    mode: str
    issuer: str | None = None
    jwks_uri: str | None = None
    audience: tuple[str, ...] = ()
    public_base_url: str | None = None


def load_environment() -> None:
    """Load local .env values for command-line/server entry points."""
    load_dotenv()


def get_google_news_language(env: Mapping[str, str] | None = None) -> str:
    """Return the Google News language code, preserving the provider's English default."""
    source = os.environ if env is None else env
    value = source.get("GOOGLE_NEWS_LANGUAGE", DEFAULT_GOOGLE_NEWS_LANGUAGE).strip()
    return value or DEFAULT_GOOGLE_NEWS_LANGUAGE


def get_google_news_country(env: Mapping[str, str] | None = None) -> str:
    """Return the Google News country code, preserving the provider's US default."""
    source = os.environ if env is None else env
    value = source.get("GOOGLE_NEWS_COUNTRY", DEFAULT_GOOGLE_NEWS_COUNTRY).strip().upper()
    return value or DEFAULT_GOOGLE_NEWS_COUNTRY


def get_google_trends_delay(env: Mapping[str, str] | None = None) -> float:
    """Read the TrendSpy request delay without caching environment state."""
    source = os.environ if env is None else env
    raw_value = source.get("GOOGLE_TRENDS_DELAY", str(DEFAULT_GOOGLE_TRENDS_DELAY))
    try:
        delay = float(raw_value)
        if not (0.0 <= delay < float("inf")):
            raise ValueError("delay must be finite and non-negative")
        return delay
    except (TypeError, ValueError):
        logger.warning(
            "Invalid GOOGLE_TRENDS_DELAY environment variable %r; using default %.1f",
            raw_value,
            DEFAULT_GOOGLE_TRENDS_DELAY,
        )
        return DEFAULT_GOOGLE_TRENDS_DELAY


def get_browser_sandbox_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return whether Playwright should explicitly enable Chromium sandboxing."""
    source = os.environ if env is None else env
    raw_value = source.get("TRENDPULSE_BROWSER_SANDBOX")
    if raw_value is None:
        return DEFAULT_BROWSER_SANDBOX

    normalized = raw_value.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False

    logger.warning(
        "Invalid TRENDPULSE_BROWSER_SANDBOX value %r; using default %s",
        raw_value,
        DEFAULT_BROWSER_SANDBOX,
    )
    return DEFAULT_BROWSER_SANDBOX


def _comma_separated_values(raw_value: str) -> tuple[str, ...]:
    return tuple(value.strip() for value in raw_value.split(",") if value.strip())


def _normalize_http_path(raw_path: str) -> str:
    path = raw_path.strip()
    if not path.startswith("/"):
        raise ValueError("TRENDPULSE_HTTP_PATH must start with '/'.")
    if "//" in path:
        raise ValueError("TRENDPULSE_HTTP_PATH must be an unambiguous non-reserved HTTP path.")
    if path != "/":
        path = path.rstrip("/")
    if (
        not path.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in path)
        or any(char in path for char in ("?", "#", "%", "\\"))
        or any(part in (".", "..") for part in path.split("/"))
        or path in ("/health", "/ready")
        or path == "/.well-known" or path.startswith("/.well-known/")
    ):
        raise ValueError("TRENDPULSE_HTTP_PATH must be an unambiguous non-reserved HTTP path.")
    return path


def _https_url(name: str, raw_value: str, *, origin_only: bool = False) -> str:
    value = raw_value.strip().rstrip("/")
    if not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in value) or "\\" in value:
        raise ValueError(f"{name} must be an absolute HTTPS URL with an unambiguous authority.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError(f"{name} must be an absolute HTTPS URL with a valid authority.") from None
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"{name} must be an absolute HTTPS URL.")
    if parsed.netloc.endswith(":") or port == 0 or "%" in parsed.netloc:
        raise ValueError(f"{name} must have a valid HTTPS authority.")
    if parsed.username is not None or parsed.password is not None or "?" in value or "#" in value:
        raise ValueError(f"{name} must not include credentials, a query, or a fragment.")
    if origin_only and parsed.path not in {"", "/"}:
        raise ValueError(f"{name} must be an HTTPS origin without a path.")
    return value


def get_remote_http_settings(env: Mapping[str, str] | None = None) -> RemoteHttpSettings:
    """Read fail-closed settings for the remote Streamable HTTP entry point."""
    source = os.environ if env is None else env
    path = _normalize_http_path(source.get("TRENDPULSE_HTTP_PATH", DEFAULT_HTTP_PATH))

    allowed_hosts = _comma_separated_values(
        source.get("TRENDPULSE_HTTP_ALLOWED_HOSTS", ",".join(DEFAULT_HTTP_ALLOWED_HOSTS))
    )
    if not allowed_hosts:
        raise ValueError("TRENDPULSE_HTTP_ALLOWED_HOSTS must contain at least one host.")

    allowed_origins = _comma_separated_values(
        source.get(
            "TRENDPULSE_HTTP_ALLOWED_ORIGINS",
            ",".join(DEFAULT_HTTP_ALLOWED_ORIGINS),
        )
    )

    return RemoteHttpSettings(
        path=path,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )


def get_remote_auth_settings(env: Mapping[str, str] | None = None) -> RemoteAuthSettings:
    """Read explicit hosted-MCP authentication settings.

    Local/private development defaults to disabled auth. The production container
    overrides this default to ``clerk`` so missing OAuth configuration fails startup.
    """
    source = os.environ if env is None else env
    mode = source.get("TRENDPULSE_AUTH_MODE", DEFAULT_AUTH_MODE).strip().lower()
    if mode == "disabled":
        return RemoteAuthSettings(mode=mode)
    if mode != "clerk":
        raise ValueError("TRENDPULSE_AUTH_MODE must be 'disabled' or 'clerk'.")

    issuer_raw = source.get("TRENDPULSE_CLERK_ISSUER", "")
    public_base_raw = source.get("TRENDPULSE_PUBLIC_BASE_URL", "")
    if not issuer_raw:
        raise ValueError("TRENDPULSE_CLERK_ISSUER is required when Clerk auth is enabled.")
    if not public_base_raw:
        raise ValueError("TRENDPULSE_PUBLIC_BASE_URL is required when Clerk auth is enabled.")

    issuer = _https_url("TRENDPULSE_CLERK_ISSUER", issuer_raw)
    public_base_url = _https_url(
        "TRENDPULSE_PUBLIC_BASE_URL",
        public_base_raw,
        origin_only=True,
    )
    jwks_raw = source.get(
        "TRENDPULSE_CLERK_JWKS_URI",
        f"{issuer}/.well-known/jwks.json",
    )
    jwks_uri = _https_url("TRENDPULSE_CLERK_JWKS_URI", jwks_raw)

    audience = _comma_separated_values(source.get("TRENDPULSE_CLERK_AUDIENCE", ""))
    if not audience:
        raise ValueError(
            "TRENDPULSE_CLERK_AUDIENCE must contain the OAuth client ID when Clerk auth is enabled."
        )

    return RemoteAuthSettings(
        mode=mode,
        issuer=issuer,
        jwks_uri=jwks_uri,
        audience=audience,
        public_base_url=public_base_url,
    )
