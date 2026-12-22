"""Módulo de automatización y grabación múltiple del navegador con Playwright.

Responsabilidad única (SRP): gestionar el ciclo de vida del contexto persistente
de Chromium y múltiples grabaciones de video (.webm) simultáneas, una por pestaña,
incluyendo la detección automática de transmisiones finalizadas.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from config import BotConfig
from stream_monitor import StreamActivityMonitor, StreamTrackState

logger = logging.getLogger(__name__)


class RecorderError(RuntimeError):
    """Error base para fallos en el grabador de pantalla."""


class NotRecordingError(RecorderError):
    """Se intentó operar sobre una grabación cuando no existe ninguna activa."""


class AmbiguousRecordingError(RecorderError):
    """Hay varias grabaciones activas y no se especificó el ID de sesión."""


class RecordingNotFoundError(RecorderError):
    """No existe una grabación activa con el ID indicado."""


@dataclass
class _RecordingSession:
    """Estado interno mutable de una pestaña en grabación."""

    session_id: int
    page: Page
    started_at: datetime
    initial_url: str
    stream_state: StreamTrackState = field(default_factory=StreamTrackState)


@dataclass(frozen=True)
class ActiveRecordingInfo:
    """Instantánea inmutable de una grabación activa (solo lectura)."""

    session_id: int
    current_url: str
    started_at: datetime


@dataclass(frozen=True)
class RecordingResult:
    """Metadatos del archivo de video generado al detener una grabación."""

    session_id: int
    video_path: Path
    started_at: datetime
    ended_at: datetime
    initial_url: str

    @property
    def duration_seconds(self) -> float:
        """Duración total de la grabación en segundos."""
        return max(0.0, (self.ended_at - self.started_at).total_seconds())


class ScreenRecorder(Protocol):
    """Contrato abstracto para cualquier grabador de navegador multi-sesión."""

    @property
    def is_recording(self) -> bool: ...

    @property
    def active_recordings(self) -> list[ActiveRecordingInfo]: ...

    def is_target_recording(self, url_or_username: str) -> bool: ...

    async def start(self, url: str, expect_stream: bool = False) -> ActiveRecordingInfo: ...

    async def navigate(self, url: str, session_id: int | None = None) -> ActiveRecordingInfo: ...

    async def stop(self, session_id: int | None = None) -> RecordingResult: ...

    async def stop_all(self) -> list[RecordingResult]: ...

    async def stop_finished_streams(self) -> list[RecordingResult]: ...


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
    """Implementación de ScreenRecorder con soporte multi-pestaña y auto-corte offline."""

    def __init__(
        self,
        config: BotConfig,
        stream_monitor: StreamActivityMonitor | None = None,
    ) -> None:
        self._config = config
        self._monitor = stream_monitor or StreamActivityMonitor(
            grace_period_s=config.offline_grace_period_s,
            checks_threshold=config.offline_checks_threshold,
        )
        self._lock = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._sessions: dict[int, _RecordingSession] = {}
        self._next_session_id = 1

    @property
    def is_recording(self) -> bool:
        return bool(self._sessions)

    @property
    def active_recordings(self) -> list[ActiveRecordingInfo]:
        return [
            ActiveRecordingInfo(
                session_id=session.session_id,
                current_url=session.page.url,
                started_at=session.started_at,
            )
            for session in self._sessions.values()
        ]

    def is_target_recording(self, url_or_username: str) -> bool:
        """Indica si ya hay una pestaña activa grabando esa misma URL o streamer."""
        needle = url_or_username.strip().rstrip("/").lower()
        if not needle:
            return False
        for session in self._sessions.values():
            for candidate in (session.initial_url, session.page.url):
                clean_candidate = candidate.rstrip("/").lower()
                if needle == clean_candidate or clean_candidate.endswith(f"/{needle}"):
                    return True
        return False

    async def start(self, url: str, expect_stream: bool = False) -> ActiveRecordingInfo:
        """Abre una nueva pestaña grabando en la URL dada (crea el navegador si hace falta)."""
        target_url = normalize_url(url)

        async with self._lock:
            created_context = self._context is None
            page: Page | None = None
            try:
                await self._ensure_context()
                assert self._context is not None

                if created_context and self._context.pages and self._context.pages[0].video is not None:
                    page = self._context.pages[0]
                else:
                    page = await self._context.new_page()

                await page.goto(
                    target_url,
                    wait_until="domcontentloaded",
                    timeout=self._config.navigation_timeout_ms,
                )

                session_id = self._next_session_id
                self._next_session_id += 1
                now = datetime.now()
                session = _RecordingSession(
                    session_id=session_id,
                    page=page,
                    started_at=now,
                    initial_url=page.url,
                    stream_state=StreamTrackState(expect_stream=expect_stream),
                )
                self._sessions[session_id] = session
                logger.info("Grabación #%d iniciada en %s", session_id, session.initial_url)
                return ActiveRecordingInfo(
                    session_id=session_id,
                    current_url=session.initial_url,
                    started_at=now,
                )
            except Exception as exc:
                if page is not None and not page.is_closed():
                    try:
                        await page.close()
                    except Exception:
                        pass
                if not self._sessions:
                    await self._cleanup_context()
                raise RecorderError(f"No se pudo iniciar la grabación: {exc}") from exc

    async def navigate(self, url: str, session_id: int | None = None) -> ActiveRecordingInfo:
        """Cambia la página web de una grabación activa sin detener el video."""
        target_url = normalize_url(url)

        async with self._lock:
            session = self._resolve_session(session_id)
            try:
                await session.page.goto(
                    target_url,
                    wait_until="domcontentloaded",
                    timeout=self._config.navigation_timeout_ms,
                )
                session.stream_state = StreamTrackState(
                    expect_stream=session.stream_state.expect_stream
                )
                logger.info("Grabación #%d navegó a %s", session.session_id, session.page.url)
                return ActiveRecordingInfo(
                    session_id=session.session_id,
                    current_url=session.page.url,
                    started_at=session.started_at,
                )
            except Exception as exc:
                raise RecorderError(f"No se pudo cargar la página '{target_url}': {exc}") from exc

    async def stop(self, session_id: int | None = None) -> RecordingResult:
        """Detiene una grabación específica y cierra el navegador solo si era la última."""
        async with self._lock:
            session = self._resolve_session(session_id)
            return await self._stop_session_locked(session)

    async def stop_all(self) -> list[RecordingResult]:
        """Detiene todas las grabaciones activas y cierra el navegador."""
        async with self._lock:
            if not self._sessions:
                raise NotRecordingError("No hay ninguna grabación activa para detener.")

            results: list[RecordingResult] = []
            for session in list(self._sessions.values()):
                results.append(await self._stop_session_locked(session))
            return results

    async def stop_finished_streams(self) -> list[RecordingResult]:
        """Inspecciona pestañas activas y detiene automáticamente las que terminaron su vivo."""
        if not self._config.auto_stop_offline or not self._sessions:
            return []

        async with self._lock:
            finished_results: list[RecordingResult] = []
            for session in list(self._sessions.values()):
                is_done = await self._monitor.is_stream_finished(
                    page=session.page,
                    started_at=session.started_at,
                    state=session.stream_state,
                )
                if is_done:
                    logger.info(
                        "Fin de transmisión detectado en #%d (%s). Guardando video...",
                        session.session_id,
                        session.initial_url,
                    )
                    try:
                        result = await self._stop_session_locked(session)
                        finished_results.append(result)
                    except RecorderError as exc:
                        logger.error("Error cerrando stream finalizado #%d: %s", session.session_id, exc)
            return finished_results

    async def _stop_session_locked(self, session: _RecordingSession) -> RecordingResult:
        """Cierra una pestaña, finaliza su .webm y libera el navegador si ya no quedan sesiones."""
        self._sessions.pop(session.session_id, None)
        video = session.page.video
        is_last_session = not self._sessions

        try:
            if not session.page.is_closed():
                await session.page.close()
            if is_last_session and self._context is not None:
                await self._context.close()
                self._context = None
            raw_video_path = Path(await video.path()) if video is not None else None
        except Exception as exc:
            raise RecorderError(
                f"Error al finalizar la grabación #{session.session_id}: {exc}"
            ) from exc
        finally:
            if not self._sessions:
                await self._cleanup_context()

        if raw_video_path is None or not raw_video_path.exists():
            raise RecorderError(
                f"La grabación #{session.session_id} terminó, pero no se encontró el archivo de video."
            )

        ended_at = datetime.now()
        final_path = self._build_output_path(session.session_id, session.started_at)
        raw_video_path.replace(final_path)

        logger.info("Video #%d guardado en %s", session.session_id, final_path)
        return RecordingResult(
            session_id=session.session_id,
            video_path=final_path,
            started_at=session.started_at,
            ended_at=ended_at,
            initial_url=session.initial_url,
        )

    def _resolve_session(self, session_id: int | None) -> _RecordingSession:
        """Resuelve la sesión objetivo cuando el usuario omite o especifica un ID."""
        if not self._sessions:
            raise NotRecordingError("No hay ninguna grabación activa en este momento.")

        if session_id is None:
            if len(self._sessions) == 1:
                return next(iter(self._sessions.values()))
            ids = ", ".join(f"#{sid}" for sid in self._sessions)
            raise AmbiguousRecordingError(
                f"Hay {len(self._sessions)} grabaciones activas ({ids}). "
                "Indica el número de grabación (ej: /parar 1) o usa /parar todas."
            )

        session = self._sessions.get(session_id)
        if session is None:
            ids = ", ".join(f"#{sid}" for sid in self._sessions)
            raise RecordingNotFoundError(
                f"No existe la grabación #{session_id}. Activas actualmente: {ids}."
            )
        return session

    async def _ensure_context(self) -> None:
        """Inicia Playwright y el perfil persistente de Chrome si aún no están abiertos."""
        if self._context is not None:
            return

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

    def _build_output_path(self, session_id: int, started_at: datetime) -> Path:
        """Genera un nombre único y legible con ID, fecha y hora para el archivo .webm."""
        timestamp = started_at.strftime("%Y%m%d_%H%M%S")
        return self._config.recordings_dir / f"grabacion_{session_id}_{timestamp}.webm"

    async def _cleanup_context(self) -> None:
        """Cierra de forma segura el contexto de Playwright y reinicia el estado global."""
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

        self._context = None
        self._playwright = None
        self._sessions.clear()
        self._next_session_id = 1
