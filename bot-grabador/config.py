"""Módulo de configuración del bot grabador de navegador.

Responsabilidad única (SRP): cargar, validar y exponer la configuración
desde variables de entorno (.env) mediante un objeto inmutable.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv


class ConfigError(ValueError):
    """Error lanzado cuando falta o es inválida una variable de configuración."""


@dataclass(frozen=True)
class BotConfig:
    """Configuración inmutable de la aplicación."""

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
    """Resuelve la carpeta de grabaciones aceptando rutas absolutas (ej. D:\\GrabacionesBot) o relativas."""
    candidate = Path((raw_dir or "grabaciones").strip() or "grabaciones").expanduser()
    return candidate if candidate.is_absolute() else (root / candidate)


def load_config(base_dir: Path | None = None) -> BotConfig:
    """Carga el archivo .env y devuelve una instancia validada de BotConfig."""
    root = base_dir or Path(__file__).resolve().parent
    env_file = root / ".env"
    load_dotenv(dotenv_path=env_file)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or token == "PEGA_AQUI_TU_TOKEN_DE_BOTFATHER":
        raise ConfigError(
            "Falta configurar TELEGRAM_BOT_TOKEN en el archivo 'bot-grabador/.env'. "
            "Copia '.env.example' a '.env' y pega el token obtenido en @BotFather."
        )

    allowed_user_id = _parse_optional_int(os.getenv("ALLOWED_USER_ID"), "ALLOWED_USER_ID")
    raw_channel = os.getenv("BROWSER_CHANNEL", "chrome").strip()
    browser_channel = raw_channel or None
    headless = _parse_bool(os.getenv("HEADLESS"), default=False)
    video_width = _parse_positive_int(os.getenv("VIDEO_WIDTH"), 1280, "VIDEO_WIDTH")
    video_height = _parse_positive_int(os.getenv("VIDEO_HEIGHT"), 720, "VIDEO_HEIGHT")

    recordings_dir = _resolve_recordings_dir(os.getenv("RECORDINGS_DIR"), root)
    recordings_dir.mkdir(parents=True, exist_ok=True)

    raw_profile_dir = os.getenv("BROWSER_PROFILE_DIR", "").strip()
    profile_dir = (
        _resolve_recordings_dir(raw_profile_dir, root)
        if raw_profile_dir
        else recordings_dir / "perfil_chrome"
    )
    profile_dir.mkdir(parents=True, exist_ok=True)

    return BotConfig(
        telegram_token=token,
        allowed_user_id=allowed_user_id,
        recordings_dir=recordings_dir,
        profile_dir=profile_dir,
        browser_channel=browser_channel,
        headless=headless,
        video_width=video_width,
        video_height=video_height,
    )
