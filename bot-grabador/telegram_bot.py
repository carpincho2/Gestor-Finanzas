"""Capa de interfaz de Telegram para controlar el grabador de navegador.

Responsabilidad única (SRP): recibir comandos de Telegram, validar permisos,
delegar la lógica de grabación al ScreenRecorder inyectado y devolver respuestas
y archivos de video al usuario.
"""

from __future__ import annotations

import logging
from datetime import datetime

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from config import BotConfig
from recorder import (
    AlreadyRecordingError,
    NotRecordingError,
    RecorderError,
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
        """Registra todos los comandos soportados por el bot."""
        self._app.add_handler(CommandHandler(["start", "ayuda", "help"], self._handle_help))
        self._app.add_handler(CommandHandler("grabar", self._handle_record))
        self._app.add_handler(CommandHandler("ir", self._handle_navigate))
        self._app.add_handler(CommandHandler("estado", self._handle_status))
        self._app.add_handler(CommandHandler("parar", self._handle_stop))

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
            "🎬 *Bot Grabador de Navegador*\n\n"
            "Comandos disponibles:\n"
            "• `/grabar <url>` — Abre el navegador en esa web y empieza a grabar.\n"
            "  Ejemplo: `/grabar https://www.wikipedia.org`\n"
            "• `/ir <url>` — Cambia de página web sin detener la grabación.\n"
            "• `/estado` — Muestra si hay una grabación activa y su duración.\n"
            "• `/parar` — Detiene la grabación, guarda el video y te lo envía.\n"
            "• `/ayuda` — Muestra este mensaje.\n\n"
            f"Tu ID de usuario de Telegram es: `{user_id}`\n"
            "(Puedes ponerlo en `ALLOWED_USER_ID` dentro de `.env` para que solo tú puedas controlar el bot)."
        )
        await update.message.reply_text(help_text, parse_mode="Markdown")

    async def _handle_record(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        url = " ".join(context.args).strip() if context.args else "https://www.google.com"
        await update.message.reply_text(f"⏳ Abriendo el navegador en `{url}` e iniciando grabación...", parse_mode="Markdown")

        try:
            opened_url = await self._recorder.start(url)
            await update.message.reply_text(
                f"🔴 *Grabación iniciada*\n"
                f"Página actual: {opened_url}\n\n"
                f"Usa `/ir <url>` para cambiar de página o `/parar` cuando quieras terminar.",
                parse_mode="Markdown",
            )
        except AlreadyRecordingError as exc:
            await update.message.reply_text(f"⚠️ {exc}")
        except RecorderError as exc:
            logger.exception("Error iniciando grabación")
            await update.message.reply_text(f"❌ {exc}")

    async def _handle_navigate(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        if not context.args:
            await update.message.reply_text("Indica una URL. Ejemplo: `/ir https://github.com`", parse_mode="Markdown")
            return

        url = " ".join(context.args).strip()
        try:
            opened_url = await self._recorder.navigate(url)
            await update.message.reply_text(f"🌐 Navegador movido a: {opened_url}")
        except (NotRecordingError, RecorderError) as exc:
            await update.message.reply_text(f"⚠️ {exc}")

    async def _handle_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        if not self._recorder.is_recording:
            await update.message.reply_text("⚪ No hay ninguna grabación en curso.")
            return

        elapsed = 0
        if self._recorder.started_at is not None:
            elapsed = int((datetime.now() - self._recorder.started_at).total_seconds())

        await update.message.reply_text(
            f"🔴 *Grabación activa*\n"
            f"• URL actual: {self._recorder.current_url}\n"
            f"• Tiempo transcurrido: {elapsed} segundos",
            parse_mode="Markdown",
        )

    async def _handle_stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        await update.message.reply_text("⏹️ Deteniendo grabación y procesando video...")

        try:
            result = await self._recorder.stop()
        except NotRecordingError as exc:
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
            f"✅ *Grabación finalizada*\n"
            f"• Duración: {result.duration_seconds:.1f} s\n"
            f"• Tamaño: {size_mb:.2f} MB\n"
            f"• Archivo local: `{result.video_path}`"
        )
        await update.message.reply_text(summary, parse_mode="Markdown")

        if size_mb > self._config.max_telegram_upload_mb:
            await update.message.reply_text(
                f"📁 El video supera el límite de envío de Telegram ({self._config.max_telegram_upload_mb:.0f} MB), "
                "pero quedó guardado en tu computadora en la ruta indicada arriba."
            )
            return

        try:
            with result.video_path.open("rb") as video_file:
                await update.message.reply_document(
                    document=video_file,
                    filename=result.video_path.name,
                    caption=f"🎥 Grabación de {result.initial_url} ({result.duration_seconds:.1f}s)",
                )
        except Exception as exc:
            logger.exception("Error enviando el video por Telegram")
            await update.message.reply_text(
                f"⚠️ El video se guardó en tu PC, pero no pude subirlo a Telegram: {exc}"
            )

    def run(self) -> None:
        """Inicia el bucle de escucha (long polling) del bot de Telegram."""
        logger.info("Bot de Telegram en ejecución. Esperando comandos...")
        self._app.run_polling(allowed_updates=Update.ALL_TYPES)
