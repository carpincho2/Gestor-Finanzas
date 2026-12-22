"""Capa de interfaz de Telegram para controlar múltiples grabaciones de navegador.

Responsabilidad única (SRP): recibir comandos de Telegram, validar permisos,
delegar la lógica de grabación al ScreenRecorder inyectado y devolver respuestas
y archivos de video al usuario.

Nota técnica: utiliza parse_mode="HTML" con html.escape() en todos los valores
dinámicos (URLs, rutas, errores) para evitar fallos de parseo cuando una URL
contiene guiones bajos '_', asteriscos '*' u otros caracteres especiales.
"""

from __future__ import annotations

import html
import logging
from datetime import datetime

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from config import BotConfig
from recorder import (
    AmbiguousRecordingError,
    NotRecordingError,
    RecorderError,
    RecordingNotFoundError,
    RecordingResult,
    ScreenRecorder,
)

logger = logging.getLogger(__name__)


class TelegramRecorderBot:
    """Bot de Telegram desacoplado de la implementación concreta del grabador."""

    def __init__(self, config: BotConfig, recorder: ScreenRecorder) -> None:
        self._config = config
        self._recorder = recorder
        self._app = Application.builder().token(config.telegram_token).build()
        self._register_handlers()

    def _register_handlers(self) -> None:
        """Registra todos los comandos soportados y el manejador global de errores."""
        self._app.add_handler(CommandHandler(["start", "ayuda", "help"], self._handle_help))
        self._app.add_handler(CommandHandler("grabar", self._handle_record))
        self._app.add_handler(CommandHandler("ir", self._handle_navigate))
        self._app.add_handler(CommandHandler("estado", self._handle_status))
        self._app.add_handler(CommandHandler("parar", self._handle_stop))
        self._app.add_error_handler(self._handle_error)

    async def _handle_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Captura errores no controlados para que el bot nunca falle en silencio."""
        logger.error("Error procesando actualización de Telegram:", exc_info=context.error)
        if isinstance(update, Update) and update.effective_message is not None:
            try:
                await update.effective_message.reply_text(
                    f"⚠️ Ocurrió un error al responder: {context.error}"
                )
            except Exception:
                logger.debug("No se pudo enviar mensaje de error de respaldo al usuario.")

    def _is_authorized(self, update: Update) -> bool:
        """Verifica si el usuario de Telegram tiene permiso para operar el bot."""
        if self._config.allowed_user_id is None:
            return True
        user = update.effective_user
        return user is not None and user.id == self._config.allowed_user_id

    async def _reject_if_unauthorized(self, update: Update) -> bool:
        """Responde con aviso de acceso denegado si el usuario no está autorizado."""
        if self._is_authorized(update):
            return False
        if update.message is not None:
            await update.message.reply_text("No tienes permiso para usar este bot.")
        logger.warning(
            "Acceso bloqueado para usuario Telegram ID=%s",
            update.effective_user.id if update.effective_user else "desconocido",
        )
        return True

    async def _handle_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        user_id = update.effective_user.id if update.effective_user else "desconocido"
        help_text = (
            "🎬 <b>Bot Grabador de Navegador (Multi-página)</b>\n\n"
            "Puedes grabar varias páginas web al mismo tiempo; cada una recibe un número (#1, #2, ...).\n\n"
            "Comandos disponibles:\n"
            "• <code>/grabar &lt;url&gt;</code> — Abre una nueva pestaña en esa web y empieza a grabar.\n"
            "  Ejemplo: <code>/grabar https://www.wikipedia.org</code>\n"
            "• <code>/ir &lt;url&gt;</code> o <code>/ir &lt;id&gt; &lt;url&gt;</code> — Cambia de página una grabación activa.\n"
            "• <code>/estado</code> — Lista todas las grabaciones activas y su duración.\n"
            "• <code>/parar</code> — Detiene la única grabación activa.\n"
            "• <code>/parar &lt;id&gt;</code> — Detiene solo esa grabación (ej: <code>/parar 1</code>).\n"
            "• <code>/parar todas</code> — Detiene todas las grabaciones activas.\n"
            "• <code>/ayuda</code> — Muestra este mensaje.\n\n"
            f"Tu ID de usuario de Telegram es: <code>{html.escape(str(user_id))}</code>\n"
            "(Puedes ponerlo en <code>ALLOWED_USER_ID</code> dentro de <code>.env</code> para que solo tú puedas controlar el bot)."
        )
        await update.message.reply_text(help_text, parse_mode=ParseMode.HTML)

    async def _handle_record(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        url = " ".join(context.args).strip() if context.args else "https://www.google.com"
        await update.message.reply_text(
            f"⏳ Abriendo pestaña en <code>{html.escape(url)}</code> e iniciando grabación...",
            parse_mode=ParseMode.HTML,
        )

        try:
            info = await self._recorder.start(url)
            total = len(self._recorder.active_recordings)
            await update.message.reply_text(
                f"🔴 <b>Grabación #{info.session_id} iniciada</b>\n"
                f"• Página: {html.escape(info.current_url)}\n"
                f"• Grabaciones activas ahora: {total}\n\n"
                f"Puedes abrir otra con <code>/grabar &lt;otra_url&gt;</code> o detener esta con "
                f"<code>/parar {info.session_id}</code>.",
                parse_mode=ParseMode.HTML,
            )
        except RecorderError as exc:
            logger.exception("Error iniciando grabación")
            await update.message.reply_text(f"❌ {exc}")

    async def _handle_navigate(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        if not context.args:
            await update.message.reply_text(
                "Indica una URL. Ejemplos:\n"
                "• <code>/ir https://github.com</code>\n"
                "• <code>/ir 2 https://github.com</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        session_id: int | None = None
        args = list(context.args)
        if len(args) >= 2 and args[0].lstrip("#").isdigit():
            session_id = int(args[0].lstrip("#"))
            url = " ".join(args[1:]).strip()
        else:
            url = " ".join(args).strip()

        try:
            info = await self._recorder.navigate(url, session_id=session_id)
            await update.message.reply_text(
                f"🌐 Grabación #{info.session_id} movida a: {info.current_url}"
            )
        except (NotRecordingError, AmbiguousRecordingError, RecordingNotFoundError, RecorderError) as exc:
            await update.message.reply_text(f"⚠️ {exc}")

    async def _handle_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        active = self._recorder.active_recordings
        if not active:
            await update.message.reply_text("⚪ No hay ninguna grabación en curso.")
            return

        now = datetime.now()
        lines = [f"🔴 <b>Grabaciones activas ({len(active)})</b>"]
        for item in active:
            elapsed = int((now - item.started_at).total_seconds())
            safe_url = html.escape(item.current_url)
            lines.append(f"• <b>#{item.session_id}</b> — {safe_url} ({elapsed} s)")
        lines.append(
            "\nUsa <code>/parar &lt;id&gt;</code> para detener una o <code>/parar todas</code> para detener todas."
        )
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

    async def _handle_stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        arg = context.args[0].strip().lower() if context.args else ""

        if arg in {"todas", "all", "*"}:
            await update.message.reply_text("⏹️ Deteniendo todas las grabaciones y procesando videos...")
            try:
                results = await self._recorder.stop_all()
            except (NotRecordingError, RecorderError) as exc:
                await update.message.reply_text(f"⚠️ {exc}")
                return
            for result in results:
                await self._send_recording_result(update, result)
            return

        session_id: int | None = None
        if arg:
            cleaned_id = arg.lstrip("#")
            if not cleaned_id.isdigit():
                await update.message.reply_text(
                    "⚠️ Uso correcto: <code>/parar</code>, <code>/parar 1</code> o <code>/parar todas</code>.",
                    parse_mode=ParseMode.HTML,
                )
                return
            session_id = int(cleaned_id)

        await update.message.reply_text("⏹️ Deteniendo grabación y procesando video...")
        try:
            result = await self._recorder.stop(session_id=session_id)
        except (NotRecordingError, AmbiguousRecordingError, RecordingNotFoundError) as exc:
            await update.message.reply_text(f"⚠️ {exc}")
            return
        except RecorderError as exc:
            logger.exception("Error deteniendo grabación")
            await update.message.reply_text(f"❌ {exc}")
            return

        await self._send_recording_result(update, result)

    async def _send_recording_result(self, update: Update, result: RecordingResult) -> None:
        """Informa al usuario dónde quedó el archivo y lo sube si cabe en Telegram."""
        if update.message is None:
            return

        size_mb = result.video_path.stat().st_size / (1024 * 1024)
        summary = (
            f"✅ <b>Grabación #{result.session_id} finalizada</b>\n"
            f"• Página inicial: {html.escape(result.initial_url)}\n"
            f"• Duración: {result.duration_seconds:.1f} s\n"
            f"• Tamaño: {size_mb:.2f} MB\n"
            f"• Archivo local: <code>{html.escape(str(result.video_path))}</code>"
        )
        await update.message.reply_text(summary, parse_mode=ParseMode.HTML)

        if size_mb > self._config.max_telegram_upload_mb:
            await update.message.reply_text(
                f"📁 El video #{result.session_id} supera el límite de envío de Telegram "
                f"({self._config.max_telegram_upload_mb:.0f} MB), pero quedó guardado en tu PC."
            )
            return

        try:
            with result.video_path.open("rb") as video_file:
                await update.message.reply_document(
                    document=video_file,
                    filename=result.video_path.name,
                    caption=(
                        f"🎥 Grabación #{result.session_id} de {result.initial_url} "
                        f"({result.duration_seconds:.1f}s)"
                    ),
                )
        except Exception as exc:
            logger.exception("Error enviando el video por Telegram")
            await update.message.reply_text(
                f"⚠️ El video #{result.session_id} se guardó en tu PC, pero no pude subirlo a Telegram: {exc}"
            )

    def run(self) -> None:
        """Inicia el bucle de escucha (long polling) del bot de Telegram."""
        logger.info("Bot de Telegram en ejecución. Esperando comandos...")
        self._app.run_polling(allowed_updates=Update.ALL_TYPES)
