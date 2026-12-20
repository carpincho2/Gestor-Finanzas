"""Módulo de automatización y grabación del navegador con Playwright.

Responsabilidad única (SRP): gestionar el ciclo de vida del navegador
Chromium y la grabación nativa de video (.webm).
Aplica Inversión de Dependencias (DIP) exponiendo el protocolo ScreenRecorder.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from config import BotConfig

logger = logging.getLogger(__name__)


class RecorderError(RuntimeError):
    """Error base para fallos en el grabador de pantalla."""


class AlreadyRecordingError(RecorderError):
    """Se intentó iniciar una grabación cuando ya existe una activa."""


class NotRecordingError(RecorderError):
    """Se intentó operar sobre una grabación cuando no hay ninguna activa."""


@dataclass(frozen=True)
class RecordingResult:
    """Metadatos del archivo de video generado al detener la grabación."""

    video_path: Path
    started_at: datetime
    ended_at: datetime
    initial_url: str

    @property
    def duration_seconds(self) -> float:
        """Duración total de la grabación en segundos."""
        return max(0.0, (self.ended_at - self.started_at).total_seconds())


class ScreenRecorder(Protocol):
    """Contrato abstracto para cualquier grabador de navegador."""

    @property
    def is_recording(self) -> bool: ...

    @property
    def current_url(self) -> str | None: ...

    @property
    def started_at(self) -> datetime | None: ...

    async def start(self, url: str) -> str: ...

    async def navigate(self, url: str) -> str: ...

    async def stop(self) -> RecordingResult: ...


def normalize_url(raw_url: str) -> str:
    """Asegura que la URL tenga esquema http:// o https:// y sea válida."""
    cleaned = raw_url.strip()
    if not cleaned:
        return "https://www.google.com"

    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"

    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RecorderError(
            f"La URL '{raw_url}' no es válida. Ejemplo correcto: https://www.wikipedia.org"
        )
    return cleaned


class PlaywrightBrowserRecorder:
    """Implementación de ScreenRecorder usando Playwright y Chromium."""

    def __init__(self, config: BotConfig) -> None:
        self._config = config
        self._lock = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._started_at: datetime | None = None
        self._initial_url: str | None = None

    @property
    def is_recording(self) -> bool:
        return self._context is not None and self._page is not None

    @property
    def current_url(self) -> str | None:
        return self._page.url if self._page is not None else None

    @property
    def started_at(self) -> datetime | None:
        return self._started_at

    async def start(self, url: str) -> str:
        """Abre Chromium, activa la grabación de video y navega a la URL dada."""
        target_url = normalize_url(url)

        async with self._lock:
            if self.is_recording:
                raise AlreadyRecordingError(
                    "Ya hay una grabación en curso. Usa /parar antes de iniciar una nueva."
                )

            try:
                self._config.recordings_dir.mkdir(parents=True, exist_ok=True)
                self._config.profile_dir.mkdir(parents=True, exist_ok=True)
                self._playwright = await async_playwright().start()

                viewport = {
                    "width": self._config.video_width,
                    "height": self._config.video_height,
                }
                context_kwargs: dict[str, object] = {
                    "headless": self._config.headless,
                    "viewport": viewport,
                    "record_video_dir": str(self._config.recordings_dir),
                    "record_video_size": viewport,
                    "ignore_default_args": ["--enable-automation"],
                    "args": ["--disable-blink-features=AutomationControlled"],
                }
                if self._config.browser_channel:
                    context_kwargs["channel"] = self._config.browser_channel

                self._context = await self._playwright.chromium.launch_persistent_context(
                    user_data_dir=str(self._config.profile_dir),
                    **context_kwargs,
                )
                self._page = (
                    self._context.pages[0]
                    if self._context.pages
                    else await self._context.new_page()
                )
                if self._page.video is None:
                    self._page = await self._context.new_page()

                await self._page.goto(
                    target_url,
                    wait_until="domcontentloaded",
                    timeout=self._config.navigation_timeout_ms,
                )
                self._started_at = datetime.now()
                self._initial_url = self._page.url
                logger.info("Grabación iniciada en %s", self._initial_url)
                return self._initial_url
            except Exception as exc:
                await self._cleanup_resources()
                raise RecorderError(f"No se pudo iniciar la grabación: {exc}") from exc

    async def navigate(self, url: str) -> str:
        """Cambia la página web actual sin detener la grabación."""
        target_url = normalize_url(url)

        async with self._lock:
            if not self.is_recording or self._page is None:
                raise NotRecordingError("No hay ninguna grabación activa en este momento.")

            try:
                await self._page.goto(
                    target_url,
                    wait_until="domcontentloaded",
                    timeout=self._config.navigation_timeout_ms,
                )
                logger.info("Navegado durante grabación a %s", self._page.url)
                return self._page.url
            except Exception as exc:
                raise RecorderError(f"No se pudo cargar la página '{target_url}': {exc}") from exc

    async def stop(self) -> RecordingResult:
        """Detiene la grabación, cierra el navegador y renombra el archivo .webm."""
        async with self._lock:
            if not self.is_recording or self._page is None or self._context is None:
                raise NotRecordingError("No hay ninguna grabación activa para detener.")

            started_at = self._started_at or datetime.now()
            initial_url = self._initial_url or self._page.url
            video = self._page.video

            try:
                # Playwright termina de escribir el archivo de video al cerrar el contexto.
                await self._page.close()
                await self._context.close()
                raw_video_path = Path(await video.path()) if video is not None else None
            except Exception as exc:
                raise RecorderError(f"Error al finalizar la grabación: {exc}") from exc
            finally:
                await self._cleanup_resources()

            if raw_video_path is None or not raw_video_path.exists():
                raise RecorderError("La grabación terminó, pero no se encontró el archivo de video.")

            ended_at = datetime.now()
            final_path = self._build_output_path(started_at)
            raw_video_path.replace(final_path)

            logger.info("Video guardado en %s", final_path)
            return RecordingResult(
                video_path=final_path,
                started_at=started_at,
                ended_at=ended_at,
                initial_url=initial_url,
            )

    def _build_output_path(self, started_at: datetime) -> Path:
        """Genera un nombre legible con fecha y hora para el archivo .webm."""
        timestamp = started_at.strftime("%Y%m%d_%H%M%S")
        return self._config.recordings_dir / f"grabacion_{timestamp}.webm"

    async def _cleanup_resources(self) -> None:
        """Cierra de forma segura todos los recursos de Playwright y reinicia el estado."""
        if self._context is not None:
            try:
                await self._context.close()
            except Exception as exc:
                logger.debug("Ignorando error al cerrar context: %s", exc)

        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception as exc:
                logger.debug("Ignorando error al detener Playwright: %s", exc)

        self._page = None
        self._context = None
        self._playwright = None
        self._started_at = None
        self._initial_url = None
