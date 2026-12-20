"""Punto de entrada principal (Composition Root) del Bot Grabador de Navegador."""

from __future__ import annotations

import logging
import sys

from config import ConfigError, load_config
from recorder import PlaywrightBrowserRecorder
from telegram_bot import TelegramRecorderBot


def configure_logging() -> None:
    """Configura un formato claro de logs para seguir paso a paso la ejecución."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    # Reduce el ruido de peticiones HTTP internas de httpx
    logging.getLogger("httpx").setLevel(logging.WARNING)


def main() -> int:
    """Ensambla las dependencias e inicia el bot."""
    configure_logging()
    logger = logging.getLogger(__name__)

    try:
        config = load_config()
    except ConfigError as exc:
        logger.error("Error de configuración: %s", exc)
        return 1

    recorder = PlaywrightBrowserRecorder(config=config)
    bot = TelegramRecorderBot(config=config, recorder=recorder)

    logger.info("Carpeta de grabaciones: %s", config.recordings_dir)
    logger.info("Modo ventana oculta (headless): %s", config.headless)
    bot.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
