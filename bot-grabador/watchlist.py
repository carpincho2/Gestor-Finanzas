"""Gestión persistente de la lista de streamers favoritas a vigilar.

Responsabilidad única (SRP): almacenar, normalizar, consultar y buscar
coincidencias de streamers favoritas en un archivo JSON local.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse


class WatchlistError(ValueError):
    """Error de validación al gestionar la lista de favoritas."""


@dataclass(frozen=True)
class WatchedStreamer:
    """Representa una streamer configurada para grabación automática."""

    username: str
    url: str

    @property
    def key(self) -> str:
        """Clave normalizada insensible a mayúsculas/minúsculas."""
        return self.username.lower()


class StreamerWatchlist:
    """Repositorio JSON en disco para administrar la lista de streamers favoritas."""

    def __init__(self, storage_path: Path, default_platform_url: str) -> None:
        self._storage_path = storage_path
        self._default_platform_url = default_platform_url.rstrip("/")
        self._items: dict[str, WatchedStreamer] = {}
        self._load()

    def list_all(self) -> list[WatchedStreamer]:
        """Devuelve todas las streamers registradas ordenadas alfabéticamente."""
        return sorted(self._items.values(), key=lambda item: item.key)

    def add(self, name_or_url: str) -> tuple[WatchedStreamer, bool]:
        """Agrega o actualiza una streamer. Devuelve (item, era_nueva)."""
        streamer = self._parse_entry(name_or_url)
        is_new = streamer.key not in self._items
        self._items[streamer.key] = streamer
        self._save()
        return streamer, is_new

    def remove(self, name_or_url: str) -> WatchedStreamer | None:
        """Elimina una streamer por nombre o URL. Devuelve la eliminada o None."""
        streamer = self._parse_entry(name_or_url)
        removed = self._items.pop(streamer.key, None)
        if removed is not None:
            self._save()
        return removed

    def find_matches_in_text(self, text: str) -> list[WatchedStreamer]:
        """Devuelve las streamers favoritas cuyo nombre aparece en el texto del correo."""
        if not text or not self._items:
            return []

        lowered = text.lower()
        matches: list[WatchedStreamer] = []
        for streamer in self.list_all():
            pattern = rf"(?<![a-z0-9_]){re.escape(streamer.key)}(?![a-z0-9_])"
            if re.search(pattern, lowered) or streamer.url.lower() in lowered:
                matches.append(streamer)
        return matches

    def _parse_entry(self, raw_value: str) -> WatchedStreamer:
        """Convierte un nombre ('Radiant_Rin') o URL completa en WatchedStreamer."""
        cleaned = raw_value.strip().strip("/")
        if not cleaned:
            raise WatchlistError("Debes indicar el nombre o la URL de la streamer.")

        if "://" in cleaned or "." in cleaned.split("/")[0]:
            full_url = cleaned if "://" in cleaned else f"https://{cleaned}"
            parsed = urlparse(full_url)
            segments = [seg for seg in parsed.path.split("/") if seg]
            if not parsed.netloc or not segments:
                raise WatchlistError(
                    f"No pude extraer el nombre de usuario desde la URL '{raw_value}'."
                )
            username = segments[0]
            clean_url = f"{parsed.scheme}://{parsed.netloc}/{username}"
            return WatchedStreamer(username=username, url=clean_url)

        username = cleaned.lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", username):
            raise WatchlistError(
                f"El nombre '{raw_value}' contiene caracteres no válidos. "
                "Usa solo letras, números, guiones o pasa la URL completa."
            )
        return WatchedStreamer(
            username=username,
            url=f"{self._default_platform_url}/{username}",
        )

    def _load(self) -> None:
        """Carga la lista desde el JSON en disco si existe."""
        if not self._storage_path.exists():
            return
        try:
            raw_data = json.loads(self._storage_path.read_text(encoding="utf-8"))
            for entry in raw_data:
                item = WatchedStreamer(username=entry["username"], url=entry["url"])
                self._items[item.key] = item
        except Exception:
            self._items = {}

    def _save(self) -> None:
        """Persiste la lista actual en disco en formato JSON legible."""
        self._storage_path.parent.mkdir(parents=True, exist_ok=True)
        payload = [asdict(item) for item in self.list_all()]
        self._storage_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
