"""Punto de entrada principal (Composition Root) del Bot Grabador de Navegador."""

from __future__ import annotations

import logging
import sys

from config import ConfigError, load_config
from email_watcher import ImapEmailWatcher
from recorder import PlaywrightBrowserRecorder
from telegram_bot import TelegramRecorderBot
from watchlist import StreamerWatchlist


def configure_logging() -> None:
    """Configura un formato claro de logs para seguir paso a paso la ejecución."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


def main() -> int:
    """Ensambla todas las dependencias (SOLID Composition Root) e inicia el bot."""
    configure_logging()
    logger = logging.getLogger(__name__)

    try:
        config = load_config()
    except ConfigError as exc:
        logger.error("Error de configuración: %s", exc)
        return 1

    watchlist_path = config.recordings_dir / "watchlist.json"
    watchlist = StreamerWatchlist(
        storage_path=watchlist_path,
        default_platform_url=config.default_platform_url,
    )
    email_watcher = ImapEmailWatcher(config=config.email, watchlist=watchlist)
    recorder = PlaywrightBrowserRecorder(config=config)
    bot = TelegramRecorderBot(
        config=config,
        recorder=recorder,
        watchlist=watchlist,
        email_watcher=email_watcher,
    )

    logger.info("Carpeta de grabaciones: %s", config.recordings_dir)
    logger.info("Favoritas cargadas: %d", len(watchlist.list_all()))
    logger.info("Vigilancia Gmail configurada: %s", email_watcher.is_configured)
    logger.info("Modo ventana oculta (headless): %s", config.headless)
    bot.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
