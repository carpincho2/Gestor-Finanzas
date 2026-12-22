"""Vigilante IMAP de notificaciones por correo electrónico (Gmail / IMAP SSL).

Responsabilidad única (SRP): consultar periódicamente la bandeja de entrada
mediante IMAP en un hilo separado, extraer remitente/asunto/cuerpo de correos
nuevos no leídos y detectar qué streamers favoritas iniciaron transmisión.
"""

from __future__ import annotations

import asyncio
import email
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import date
from email.header import decode_header
from email.message import Message

from config import EmailConfig
from watchlist import StreamerWatchlist, WatchedStreamer

logger = logging.getLogger(__name__)

_IMAP_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


class EmailWatcherError(RuntimeError):
    """Error de conexión o autenticación IMAP."""


@dataclass(frozen=True)
class LiveEmailMatch:
    """Resultado cuando un correo nuevo coincide con una streamer favorita."""

    streamer: WatchedStreamer
    subject: str
    sender: str


def _decode_mime_header(raw_header: str | None) -> str:
    """Decodifica encabezados MIME (UTF-8 / Base64 / Quoted-Printable) a texto limpio."""
    if not raw_header:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw_header):
        if isinstance(chunk, bytes):
            encoding = charset or "utf-8"
            try:
                parts.append(chunk.decode(encoding, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _extract_email_text(msg: Message) -> str:
    """Extrae texto plano y HTML (sin etiquetas) de un mensaje de correo."""
    chunks: list[str] = []
    for part in msg.walk():
        content_type = part.get_content_type()
        if content_type not in {"text/plain", "text/html"}:
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            decoded = payload.decode(charset, errors="replace")
        except LookupError:
            decoded = payload.decode("utf-8", errors="replace")
        if content_type == "text/html":
            decoded = re.sub(r"<[^>]+>", " ", decoded)
        chunks.append(decoded)
    return "\n".join(chunks)


def _format_imap_date(target: date) -> str:
    """Formatea una fecha al estándar IMAP DD-Mon-YYYY (independiente del locale de Windows)."""
    month_abbr = _IMAP_MONTHS[target.month - 1]
    return f"{target.day:02d}-{month_abbr}-{target.year}"


class ImapEmailWatcher:
    """Consulta correos no leídos de hoy y detecta avisos de streamers favoritas."""

    def __init__(self, config: EmailConfig, watchlist: StreamerWatchlist) -> None:
        self._config = config
        self._watchlist = watchlist
        self._processed_uids: set[bytes] = set()

    @property
    def is_configured(self) -> bool:
        return self._config.is_configured

    async def test_connection(self) -> int:
        """Verifica login IMAP y devuelve la cantidad de correos no leídos de hoy."""
        if not self._config.is_configured:
            raise EmailWatcherError(
                "Falta configurar EMAIL_ADDRESS y EMAIL_APP_PASSWORD en 'bot-grabador/.env'."
            )
        return await asyncio.to_thread(self._test_connection_sync)

    async def check_new_notifications(self) -> list[LiveEmailMatch]:
        """Revisa correos nuevos no leídos y devuelve las streamers favoritas detectadas."""
        if not self._config.is_configured or not self._watchlist.list_all():
            return []
        return await asyncio.to_thread(self._poll_unseen_sync)

    def _connect(self) -> imaplib.IMAP4_SSL:
        """Abre conexión autenticada IMAP4_SSL."""
        try:
            client = imaplib.IMAP4_SSL(self._config.imap_host, self._config.imap_port)
            client.login(self._config.address, self._config.app_password)
            client.select("INBOX")
            return client
        except imaplib.IMAP4.error as exc:
            raise EmailWatcherError(
                f"Error de autenticación IMAP en {self._config.imap_host}. "
                "Verifica que EMAIL_ADDRESS sea correcto y que uses una Contraseña de Aplicación de Google (16 letras)."
            ) from exc
        except Exception as exc:
            raise EmailWatcherError(f"No se pudo conectar a {self._config.imap_host}: {exc}") from exc

    def _test_connection_sync(self) -> int:
        client = self._connect()
        try:
            today_str = _format_imap_date(date.today())
            status, data = client.uid("search", None, f"(UNSEEN SINCE {today_str})")
            if status != "OK" or not data or not data[0]:
                return 0
            return len(data[0].split())
        finally:
            try:
                client.logout()
            except Exception:
                pass

    def _poll_unseen_sync(self) -> list[LiveEmailMatch]:
        client = self._connect()
        matches: list[LiveEmailMatch] = []
        try:
            today_str = _format_imap_date(date.today())
            status, data = client.uid("search", None, f"(UNSEEN SINCE {today_str})")
            if status != "OK" or not data or not data[0]:
                return []

            for uid in data[0].split():
                if uid in self._processed_uids:
                    continue

                # PEEK evita marcar como leído correos personales que no sean del bot.
                fetch_status, msg_data = client.uid("fetch", uid, "(BODY.PEEK[])")
                self._processed_uids.add(uid)
                if fetch_status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue

                raw_bytes = msg_data[0][1]
                msg = email.message_from_bytes(raw_bytes)
                sender = _decode_mime_header(msg.get("From"))
                subject = _decode_mime_header(msg.get("Subject"))

                if self._config.sender_filter and self._config.sender_filter not in sender.lower():
                    continue

                body_text = _extract_email_text(msg)
                combined_text = f"{subject}\n{body_text}"
                found_streamers = self._watchlist.find_matches_in_text(combined_text)
                if not found_streamers:
                    continue

                # Marca como leído solo los correos que dispararon grabación automática.
                client.uid("store", uid, "+FLAGS", "(\\Seen)")
                for streamer in found_streamers:
                    matches.append(
                        LiveEmailMatch(streamer=streamer, subject=subject, sender=sender)
                    )
            return matches
        finally:
            try:
                client.logout()
            except Exception:
                pass
