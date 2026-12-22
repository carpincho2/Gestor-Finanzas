"""Módulo de configuración del bot grabador de navegador.

Responsabilidad única (SRP): cargar, validar y exponer la configuración
desde variables de entorno (.env) mediante objetos inmutables.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv


class ConfigError(ValueError):
    """Error lanzado cuando falta o es inválida una variable de configuración."""


@dataclass(frozen=True)
class EmailConfig:
    """Configuración inmutable para la vigilancia de notificaciones por IMAP."""

    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    address: str = ""
    app_password: str = ""
    sender_filter: str = ""
    poll_interval_s: int = 45

    @property
    def is_configured(self) -> bool:
        """Indica si el usuario configuró correo y contraseña de aplicación."""
        return bool(self.address and self.app_password)


@dataclass(frozen=True)
class BotConfig:
    """Configuración inmutable principal de la aplicación."""

    telegram_token: str
    allowed_user_id: int | None
    recordings_dir: Path
    profile_dir: Path
    browser_channel: str | None = "chrome"
    headless: bool = False
    video_width: int = 1280
    video_height: int = 720
    navigation_timeout_ms: int = 30_000
    max_telegram_upload_mb: float = 48.0
    default_platform_url: str = "https://es.stripchat.com"
    auto_stop_offline: bool = True
    offline_check_interval_s: int = 30
    offline_checks_threshold: int = 3
    offline_grace_period_s: int = 90
    email: EmailConfig = EmailConfig()


def _parse_bool(value: str | None, default: bool) -> bool:
    """Convierte una cadena de entorno ('true'/'false') a booleano."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "si", "sí", "on"}


def _parse_optional_int(value: str | None, var_name: str) -> int | None:
    """Convierte una variable opcional a entero o devuelve None si está vacía."""
    if value is None or not value.strip():
        return None
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ConfigError(
            f"La variable {var_name} debe ser un número entero válido (recibido: '{value}')."
        ) from exc


def _parse_positive_int(value: str | None, default: int, var_name: str) -> int:
    """Convierte una variable a entero positivo o usa el valor por defecto."""
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ConfigError(f"La variable {var_name} debe ser un número entero.") from exc
    if parsed <= 0:
        raise ConfigError(f"La variable {var_name} debe ser mayor que cero.")
    return parsed


def _resolve_recordings_dir(raw_dir: str | None, root: Path) -> Path:
    """Resuelve carpetas aceptando rutas absolutas (ej. D:\\GrabacionesBot) o relativas."""
    candidate = Path((raw_dir or "grabaciones").strip() or "grabaciones").expanduser()
    return candidate if candidate.is_absolute() else (root / candidate)


def _load_email_config() -> EmailConfig:
    """Construye la configuración IMAP limpiando espacios en contraseñas de aplicación."""
    raw_password = os.getenv("EMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    return EmailConfig(
        imap_host=os.getenv("EMAIL_IMAP_HOST", "imap.gmail.com").strip() or "imap.gmail.com",
        imap_port=_parse_positive_int(os.getenv("EMAIL_IMAP_PORT"), 993, "EMAIL_IMAP_PORT"),
        address=os.getenv("EMAIL_ADDRESS", "").strip(),
        app_password=raw_password,
        sender_filter=os.getenv("EMAIL_SENDER_FILTER", "").strip().lower(),
        poll_interval_s=_parse_positive_int(
            os.getenv("EMAIL_POLL_INTERVAL_S"), 45, "EMAIL_POLL_INTERVAL_S"
        ),
    )


def load_config(base_dir: Path | None = None) -> BotConfig:
    """Carga el archivo .env y devuelve una instancia validada de BotConfig."""
    root = base_dir or Path(__file__).resolve().parent
    load_dotenv(dotenv_path=root / ".env")

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or token == "PEGA_AQUI_TU_TOKEN_DE_BOTFATHER":
        raise ConfigError(
            "Falta configurar TELEGRAM_BOT_TOKEN en el archivo 'bot-grabador/.env'. "
            "Copia '.env.example' a '.env' y pega el token obtenido en @BotFather."
        )

    recordings_dir = _resolve_recordings_dir(os.getenv("RECORDINGS_DIR"), root)
    recordings_dir.mkdir(parents=True, exist_ok=True)

    raw_profile_dir = os.getenv("BROWSER_PROFILE_DIR", "").strip()
    profile_dir = (
        _resolve_recordings_dir(raw_profile_dir, root)
        if raw_profile_dir
        else recordings_dir / "perfil_chrome"
    )
    profile_dir.mkdir(parents=True, exist_ok=True)

    raw_channel = os.getenv("BROWSER_CHANNEL", "chrome").strip()
    base_platform = (
        os.getenv("DEFAULT_PLATFORM_URL", "https://es.stripchat.com").strip().rstrip("/")
        or "https://es.stripchat.com"
    )

    return BotConfig(
        telegram_token=token,
        allowed_user_id=_parse_optional_int(os.getenv("ALLOWED_USER_ID"), "ALLOWED_USER_ID"),
        recordings_dir=recordings_dir,
        profile_dir=profile_dir,
        browser_channel=raw_channel or None,
        headless=_parse_bool(os.getenv("HEADLESS"), default=False),
        video_width=_parse_positive_int(os.getenv("VIDEO_WIDTH"), 1280, "VIDEO_WIDTH"),
        video_height=_parse_positive_int(os.getenv("VIDEO_HEIGHT"), 720, "VIDEO_HEIGHT"),
        default_platform_url=base_platform,
        auto_stop_offline=_parse_bool(os.getenv("AUTO_STOP_OFFLINE"), default=True),
        offline_check_interval_s=_parse_positive_int(
            os.getenv("OFFLINE_CHECK_INTERVAL_S"), 30, "OFFLINE_CHECK_INTERVAL_S"
        ),
        offline_checks_threshold=_parse_positive_int(
            os.getenv("OFFLINE_CHECKS_THRESHOLD"), 3, "OFFLINE_CHECKS_THRESHOLD"
        ),
        offline_grace_period_s=_parse_positive_int(
            os.getenv("OFFLINE_GRACE_PERIOD_S"), 90, "OFFLINE_GRACE_PERIOD_S"
        ),
        email=_load_email_config(),
    )
