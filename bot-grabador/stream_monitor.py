"""Monitor de actividad de transmisión en vivo dentro de una pestaña Playwright.

Responsabilidad única (SRP): inspeccionar el estado de reproducción HTML5 (<video>)
de una página para detectar cuándo una transmisión en vivo ha finalizado, evitando
falsos positivos por microcortes o en páginas estáticas sin video.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from playwright.async_api import Page

logger = logging.getLogger(__name__)

_INSPECT_VIDEO_JS = """
() => {
    const videos = Array.from(document.querySelectorAll('video'));
    if (videos.length === 0) {
        return { hasVideo: false, active: false, maxTime: 0 };
    }
    let active = false;
    let maxTime = 0;
    for (const v of videos) {
        const t = Number(v.currentTime || 0);
        if (t > maxTime) {
            maxTime = t;
        }
        if (!v.paused && !v.ended && v.readyState >= 2) {
            active = true;
        }
    }
    return { hasVideo: true, active, maxTime };
}
"""


@dataclass
class StreamTrackState:
    """Historial de progreso de video de una sesión de grabación."""

    expect_stream: bool = False
    saw_active_video: bool = False
    last_video_time: float = -1.0
    stalled_checks: int = 0


class StreamActivityMonitor:
    """Evalúa si una pestaña en grabación sigue transmitiendo video activo."""

    def __init__(self, grace_period_s: int = 90, checks_threshold: int = 3) -> None:
        self._grace_period_s = grace_period_s
        self._checks_threshold = checks_threshold

    async def is_stream_finished(
        self,
        page: Page,
        started_at: datetime,
        state: StreamTrackState,
    ) -> bool:
        """Devuelve True si el stream estuvo activo (o era esperado) y lleva N chequeos detenido."""
        elapsed_s = (datetime.now() - started_at).total_seconds()
        if page.is_closed():
            return True

        try:
            snapshot = await page.evaluate(_INSPECT_VIDEO_JS)
        except Exception as exc:
            logger.debug("No se pudo inspeccionar <video> en %s: %s", page.url, exc)
            return False

        has_video = bool(snapshot.get("hasVideo"))
        is_active = bool(snapshot.get("active"))
        current_time = float(snapshot.get("maxTime", 0.0))

        progressed = has_video and is_active and current_time > state.last_video_time + 0.05
        if progressed:
            state.saw_active_video = True
            state.last_video_time = current_time
            state.stalled_checks = 0
            return False

        # Todavía dentro del período de gracia inicial para que cargue el reproductor.
        if elapsed_s < self._grace_period_s:
            if has_video:
                state.last_video_time = max(state.last_video_time, current_time)
            return False

        # Si fue una página web normal abierta a mano que nunca tuvo video, no la cerramos sola.
        if not state.saw_active_video and not state.expect_stream:
            return False

        state.stalled_checks += 1
        logger.info(
            "Stream sin avance en %s (chequeo %d/%d)",
            page.url,
            state.stalled_checks,
            self._checks_threshold,
        )
        return state.stalled_checks >= self._checks_threshold
