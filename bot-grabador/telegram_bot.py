"""Capa de interfaz de Telegram y orquestación de tareas automáticas en segundo plano.

Responsabilidad única (SRP): recibir comandos de Telegram, gestionar la lista de
favoritas del usuario, ejecutar los bucles periódicos de vigilancia de correo
y detección de fin de stream, y notificar resultados en HTML seguro.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
from datetime import datetime
from pathlib import Path

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from config import BotConfig
from email_watcher import EmailWatcherError, ImapEmailWatcher
from recorder import (
    AmbiguousRecordingError,
    NotRecordingError,
    RecorderError,
    RecordingNotFoundError,
    RecordingResult,
    ScreenRecorder,
)
from watchlist import StreamerWatchlist, WatchlistError

logger = logging.getLogger(__name__)


class TelegramRecorderBot:
    """Bot de Telegram con grabación multi-pestaña, vigilancia Gmail y auto-corte."""

    def __init__(
        self,
        config: BotConfig,
        recorder: ScreenRecorder,
        watchlist: StreamerWatchlist,
        email_watcher: ImapEmailWatcher,
    ) -> None:
        self._config = config
        self._recorder = recorder
        self._watchlist = watchlist
        self._email_watcher = email_watcher
        self._state_path = config.recordings_dir / "bot_state.json"
        self._notify_chat_id: int | None = self._load_saved_chat_id() or config.allowed_user_id
        self._background_tasks: list[asyncio.Task[None]] = []

        self._app = (
            Application.builder()
            .token(config.telegram_token)
            .post_init(self._on_startup)
            .post_shutdown(self._on_shutdown)
            .build()
        )
        self._register_handlers()

    def _register_handlers(self) -> None:
        """Registra todos los comandos soportados y el manejador global de errores."""
        self._app.add_handler(CommandHandler(["start", "ayuda", "help"], self._handle_help))
        self._app.add_handler(CommandHandler("grabar", self._handle_record))
        self._app.add_handler(CommandHandler("ir", self._handle_navigate))
        self._app.add_handler(CommandHandler("estado", self._handle_status))
        self._app.add_handler(CommandHandler("parar", self._handle_stop))
        self._app.add_handler(CommandHandler("favoritas", self._handle_favorites))
        self._app.add_handler(CommandHandler("agregar", self._handle_add_favorite))
        self._app.add_handler(CommandHandler("quitar", self._handle_remove_favorite))
        self._app.add_handler(CommandHandler("correo", self._handle_email_status))
        self._app.add_error_handler(self._handle_error)

    async def _on_startup(self, app: Application) -> None:
        """Inicia las tareas asíncronas periódicas al arrancar el bot."""
        self._background_tasks = [
            asyncio.create_task(self._email_polling_loop(), name="email_watcher_loop"),
            asyncio.create_task(self._stream_monitor_loop(), name="stream_monitor_loop"),
        ]
        logger.info(
            "Tareas automáticas activas (correo configurado=%s, auto-corte offline=%s)",
            self._email_watcher.is_configured,
            self._config.auto_stop_offline,
        )

    async def _on_shutdown(self, app: Application) -> None:
        """Cancela limpiamente las tareas en segundo plano al apagar el bot."""
        for task in self._background_tasks:
            task.cancel()
        if self._background_tasks:
            await asyncio.gather(*self._background_tasks, return_exceptions=True)
        self._background_tasks.clear()

    async def _email_polling_loop(self) -> None:
        """Revisa periódicamente Gmail e inicia grabaciones de streamers favoritas."""
        interval = self._config.email.poll_interval_s
        while True:
            try:
                if self._email_watcher.is_configured:
                    matches = await self._email_watcher.check_new_notifications()
                    for match in matches:
                        await self._auto_start_from_email(
                            username=match.streamer.username,
                            url=match.streamer.url,
                            subject=match.subject,
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Error revisando notificaciones por correo: %s", exc)
            await asyncio.sleep(interval)

    async def _auto_start_from_email(self, username: str, url: str, subject: str) -> None:
        """Inicia la grabación automática si esa streamer no se está grabando aún."""
        if self._recorder.is_target_recording(username) or self._recorder.is_target_recording(url):
            logger.info("Ignorando aviso por correo de %s: ya está en grabación.", username)
            return

        try:
            info = await self._recorder.start(url, expect_stream=True)
            await self._notify_user_html(
                f"📧 <b>Notificación por correo detectada</b>\n"
                f"• Streamer: <b>{html.escape(username)}</b>\n"
                f"• Asunto: {html.escape(subject or '(sin asunto)')}\n"
                f"• Grabación <b>#{info.session_id}</b> iniciada automáticamente en {html.escape(info.current_url)}"
            )
        except RecorderError as exc:
            logger.error("Fallo al iniciar grabación automática de %s: %s", username, exc)
            await self._notify_user_html(
                f"⚠️ Detecté correo de <b>{html.escape(username)}</b>, pero falló al iniciar grabación: "
                f"{html.escape(str(exc))}"
            )

    async def _stream_monitor_loop(self) -> None:
        """Verifica periódicamente si algún stream en vivo terminó y guarda su video."""
        interval = self._config.offline_check_interval_s
        while True:
            try:
                if self._config.auto_stop_offline and self._recorder.is_recording:
                    finished = await self._recorder.stop_finished_streams()
                    for result in finished:
                        await self._send_recording_result_to_chat(
                            chat_id=self._notify_chat_id,
                            result=result,
                            auto_stopped=True,
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Error en monitor automático de streams: %s", exc)
            await asyncio.sleep(interval)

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
        """Verifica permisos y registra el chat_id autorizado para avisos automáticos."""
        user = update.effective_user
        if self._config.allowed_user_id is not None:
            if user is None or user.id != self._config.allowed_user_id:
                return False
        if update.effective_chat is not None:
            self._remember_chat_id(update.effective_chat.id)
        return True

    async def _reject_if_unauthorized(self, update: Update) -> bool:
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
            "🎬 <b>Bot Grabador de Navegador (Multi-página + Auto-Email)</b>\n\n"
            "<b>Grabación manual:</b>\n"
            "• <code>/grabar &lt;url&gt;</code> — Abre una pestaña y empieza a grabar.\n"
            "• <code>/ir &lt;url&gt;</code> o <code>/ir &lt;id&gt; &lt;url&gt;</code> — Cambia la URL de una grabación.\n"
            "• <code>/estado</code> — Lista todas las grabaciones activas.\n"
            "• <code>/parar</code>, <code>/parar &lt;id&gt;</code> o <code>/parar todas</code> — Detiene y guarda.\n\n"
            "<b>Grabación automática por Gmail:</b>\n"
            "• <code>/favoritas</code> — Muestra tu lista de streamers vigiladas.\n"
            "• <code>/agregar &lt;nombre_o_url&gt;</code> — Agrega una o varias favoritas.\n"
            "  Ejemplo: <code>/agregar Radiant_Rin AriaMallow</code>\n"
            "• <code>/quitar &lt;nombre&gt;</code> — Quita una streamer de la lista.\n"
            "• <code>/correo</code> o <code>/correo probar</code> — Estado y prueba de conexión a Gmail.\n\n"
            f"Tu ID de Telegram: <code>{html.escape(str(user_id))}</code>"
        )
        await update.message.reply_text(help_text, parse_mode=ParseMode.HTML)

    async def _handle_record(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        raw_target = " ".join(context.args).strip() if context.args else "https://www.google.com"
        # Si escribe solo un nombre sin puntos ni barras (ej: /grabar Radiant_Rin), usa la plataforma por defecto.
        if "://" not in raw_target and "." not in raw_target.split("/")[0]:
            url = f"{self._config.default_platform_url}/{raw_target.lstrip('@')}"
        else:
            url = raw_target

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
                f"Se detendrá sola si termina el vivo, o usa <code>/parar {info.session_id}</code>.",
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
            lines.append(f"• <b>#{item.session_id}</b> — {html.escape(item.current_url)} ({elapsed} s)")
        lines.append(
            "\nUsa <code>/parar &lt;id&gt;</code> para detener una o <code>/parar todas</code> para detener todas."
        )
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

    async def _handle_stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        chat_id = update.effective_chat.id if update.effective_chat else self._notify_chat_id
        arg = context.args[0].strip().lower() if context.args else ""

        if arg in {"todas", "all", "*"}:
            await update.message.reply_text("⏹️ Deteniendo todas las grabaciones y procesando videos...")
            try:
                results = await self._recorder.stop_all()
            except (NotRecordingError, RecorderError) as exc:
                await update.message.reply_text(f"⚠️ {exc}")
                return
            for result in results:
                await self._send_recording_result_to_chat(chat_id, result, auto_stopped=False)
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

        await self._send_recording_result_to_chat(chat_id, result, auto_stopped=False)

    async def _handle_favorites(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        items = self._watchlist.list_all()
        email_state = "✅ Conectado" if self._email_watcher.is_configured else "⚠️ Falta configurar en .env"
        if not items:
            await update.message.reply_text(
                f"⭐ <b>Lista de favoritas vacía</b>\n"
                f"• Lector Gmail: {email_state}\n\n"
                f"Agrega streamers con:\n<code>/agregar NombreStreamer</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        lines = [
            f"⭐ <b>Streamers favoritas ({len(items)})</b>",
            f"• Lector Gmail: {email_state}\n",
        ]
        for item in items:
            rec_badge = " 🔴 <i>(grabando)</i>" if self._recorder.is_target_recording(item.username) else ""
            lines.append(f"• <b>{html.escape(item.username)}</b> — {html.escape(item.url)}{rec_badge}")
        lines.append("\nUsa <code>/agregar &lt;nombre&gt;</code> o <code>/quitar &lt;nombre&gt;</code>.")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

    async def _handle_add_favorite(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        if not context.args:
            await update.message.reply_text(
                "Indica al menos un nombre o URL.\nEjemplo: <code>/agregar Radiant_Rin</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        added_lines: list[str] = []
        for raw_item in context.args:
            try:
                streamer, is_new = self._watchlist.add(raw_item)
                verb = "Agregada" if is_new else "Actualizada"
                added_lines.append(
                    f"✅ {verb}: <b>{html.escape(streamer.username)}</b> ({html.escape(streamer.url)})"
                )
            except WatchlistError as exc:
                added_lines.append(f"⚠️ {html.escape(str(exc))}")

        await update.message.reply_text("\n".join(added_lines), parse_mode=ParseMode.HTML)

    async def _handle_remove_favorite(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        if not context.args:
            await update.message.reply_text(
                "Indica el nombre a quitar.\nEjemplo: <code>/quitar Radiant_Rin</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        removed_lines: list[str] = []
        for raw_item in context.args:
            try:
                removed = self._watchlist.remove(raw_item)
                if removed is None:
                    removed_lines.append(f"⚪ <code>{html.escape(raw_item)}</code> no estaba en la lista.")
                else:
                    removed_lines.append(f"🗑️ Eliminada: <b>{html.escape(removed.username)}</b>")
            except WatchlistError as exc:
                removed_lines.append(f"⚠️ {html.escape(str(exc))}")

        await update.message.reply_text("\n".join(removed_lines), parse_mode=ParseMode.HTML)

    async def _handle_email_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._reject_if_unauthorized(update) or update.message is None:
            return

        subcmd = context.args[0].strip().lower() if context.args else ""
        if subcmd in {"probar", "test"}:
            await update.message.reply_text("🔄 Probando conexión IMAP con Gmail...")
            try:
                unseen_today = await self._email_watcher.test_connection()
                await update.message.reply_text(
                    f"✅ <b>Conexión exitosa a Gmail</b>\n"
                    f"• Cuenta: <code>{html.escape(self._config.email.address)}</code>\n"
                    f"• Correos no leídos de hoy en bandeja: {unseen_today}\n"
                    f"• Streamers en tu lista: {len(self._watchlist.list_all())}",
                    parse_mode=ParseMode.HTML,
                )
            except EmailWatcherError as exc:
                await update.message.reply_text(f"❌ {exc}")
            return

        email_cfg = self._config.email
        if not email_cfg.is_configured:
            await update.message.reply_text(
                "📧 <b>Vigilancia de Gmail aún no configurada</b>\n\n"
                "Completa estas dos líneas en <code>bot-grabador/.env</code>:\n"
                "<code>EMAIL_ADDRESS=tu_correo@gmail.com</code>\n"
                "<code>EMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx</code>\n\n"
                "Luego reinicia el bot y envía <code>/correo probar</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

        sender_info = email_cfg.sender_filter or "(cualquier remitente)"
        await update.message.reply_text(
            f"📧 <b>Vigilancia de Gmail activa</b>\n"
            f"• Cuenta: <code>{html.escape(email_cfg.address)}</code>\n"
            f"• Servidor: <code>{html.escape(email_cfg.imap_host)}:{email_cfg.imap_port}</code>\n"
            f"• Filtro remitente: <code>{html.escape(sender_info)}</code>\n"
            f"• Revisión cada: {email_cfg.poll_interval_s} s\n"
            f"• Favoritas vigiladas: {len(self._watchlist.list_all())}\n\n"
            f"Envía <code>/correo probar</code> para verificar el login ahora mismo.",
            parse_mode=ParseMode.HTML,
        )

    async def _send_recording_result_to_chat(
        self,
        chat_id: int | None,
        result: RecordingResult,
        auto_stopped: bool,
    ) -> None:
        """Envía el resumen y archivo .webm al chat activo (tanto en corte manual como automático)."""
        if chat_id is None:
            logger.info("Video #%d guardado en %s (sin chat_id para notificar).", result.session_id, result.video_path)
            return

        size_mb = result.video_path.stat().st_size / (1024 * 1024)
        header = (
            f"🏁 <b>Transmisión finalizada automáticamente (#{result.session_id})</b>"
            if auto_stopped
            else f"✅ <b>Grabación #{result.session_id} finalizada</b>"
        )
        summary = (
            f"{header}\n"
            f"• Página inicial: {html.escape(result.initial_url)}\n"
            f"• Duración: {result.duration_seconds:.1f} s\n"
            f"• Tamaño: {size_mb:.2f} MB\n"
            f"• Archivo local: <code>{html.escape(str(result.video_path))}</code>"
        )
        await self._app.bot.send_message(chat_id=chat_id, text=summary, parse_mode=ParseMode.HTML)

        if size_mb > self._config.max_telegram_upload_mb:
            await self._app.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"📁 El video #{result.session_id} supera el límite de envío de Telegram "
                    f"({self._config.max_telegram_upload_mb:.0f} MB), pero quedó guardado en tu PC."
                ),
            )
            return

        try:
            with result.video_path.open("rb") as video_file:
                await self._app.bot.send_document(
                    chat_id=chat_id,
                    document=video_file,
                    filename=result.video_path.name,
                    caption=(
                        f"🎥 Grabación #{result.session_id} de {result.initial_url} "
                        f"({result.duration_seconds:.1f}s)"
                    ),
                )
        except Exception as exc:
            logger.exception("Error enviando el video por Telegram")
            await self._app.bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ El video #{result.session_id} se guardó en tu PC, pero no pude subirlo a Telegram: {exc}",
            )

    async def _notify_user_html(self, html_message: str) -> None:
        """Envía una notificación HTML proactiva al usuario si ya conocemos su chat_id."""
        if self._notify_chat_id is None:
            return
        try:
            await self._app.bot.send_message(
                chat_id=self._notify_chat_id,
                text=html_message,
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            logger.warning("No se pudo enviar notificación automática a Telegram: %s", exc)

    def _load_saved_chat_id(self) -> int | None:
        if not self._state_path.exists():
            return None
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            value = data.get("notify_chat_id")
            return int(value) if value is not None else None
        except Exception:
            return None

    def _remember_chat_id(self, chat_id: int) -> None:
        if self._notify_chat_id == chat_id:
            return
        self._notify_chat_id = chat_id
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps({"notify_chat_id": chat_id}, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.debug("No se pudo persistir notify_chat_id: %s", exc)

    def run(self) -> None:
        """Inicia el bucle de escucha (long polling) del bot de Telegram."""
        logger.info("Bot de Telegram en ejecución. Esperando comandos...")
        self._app.run_polling(allowed_updates=Update.ALL_TYPES)
