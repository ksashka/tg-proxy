import asyncio
import logging
import re
import signal
from typing import Optional, Dict, Any

import aiohttp
import click
from pydantic import ConfigDict
from pydantic_settings import BaseSettings
from telegram import Update
from telegram.ext import Application, ApplicationBuilder, ContextTypes, TypeHandler, Defaults

try:
    # When running as a module (python -m src.main), use relative import
    from .webhook_queue import WebhookQueueProcessor, mask_token_in_url
except ImportError:
    # When running directly (python src/main.py), use absolute import
    from webhook_queue import WebhookQueueProcessor, mask_token_in_url


import logging


def mask_token_in_url(text: str) -> str:
    """
    Маскирует токен бота в тексте (включая URL), заменяя внутреннюю часть на звездочки.
    """
    # Регулярное выражение для поиска токенов ботов в тексте (URL или просто токены)
    # Telegram bot tokens have the format: digits:letters (typically 10-20 digits followed by a colon and a long string of characters)
    bot_token_pattern = r'(\d{8,20}:[a-zA-Z0-9_-]{20,})'

    def replace_token(match):
        token = match.group(0)
        # Keep first 5 and last 5 characters, mask the middle with *
        if len(token) > 10:
            return f"{token[:5]}***{token[-5:]}"
        else:
            return f"***"

    return re.sub(bot_token_pattern, replace_token, text)


class TokenFilter(logging.Filter):
    """
    Custom logging filter to mask bot tokens in log messages.
    """
    def filter(self, record: logging.LogRecord) -> bool:
        # Mask tokens in the log message
        record.msg = mask_token_in_url(str(record.msg))
        if isinstance(record.args, dict):
            # Process any string arguments that may contain tokens
            for key, value in record.args.items():
                if isinstance(value, str):
                    record.args[key] = mask_token_in_url(value)
        elif record.args:
            # Handle non-dict args (tuples, lists, etc.)
            record.args = tuple(
                mask_token_in_url(str(arg)) if isinstance(arg, str) else arg
                for arg in record.args
            )

        return True


class MaskingFormatter(logging.Formatter):
    """
    Custom formatter that masks bot tokens in log messages.
    """
    def format(self, record):
        # Format the record first using the parent formatter
        formatted_message = super().format(record)
        # Then mask any tokens in the formatted message
        return mask_token_in_url(formatted_message)


class Settings(BaseSettings):
    """Конфигурация через переменные окружения или .env файл"""

    bot_token: str
    target_webhook_url: str
    secret_token: Optional[str] = None
    max_file_size_mb: Optional[int] = 50
    log_level: str = "INFO"
    polling_timeout: int = 10  # Timeout for long polling (seconds Telegram waits for updates before responding)
    webhook_timeout: int = 60  # Timeout for webhook requests
    disable_webhook: bool = False
    console_json_output: bool = False

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra='ignore'  # Ignore extra environment variables that don't map to fields
    )


def apply_token_filters():
    """Apply token masking filters to relevant loggers."""
    # Apply token masking filter to telegram library loggers
    telegram_logger = logging.getLogger('telegram')
    telegram_logger.addFilter(TokenFilter())

    # Apply token masking filter to other loggers that might contain bot tokens
    telegram_ext_logger = logging.getLogger('telegram.ext')
    telegram_ext_logger.addFilter(TokenFilter())

    # Also apply to root logger to catch any other loggers that might output tokens
    root_logger = logging.getLogger()
    root_logger.addFilter(TokenFilter())


def setup_httpx_token_filter():
    """Apply token masking specifically to httpx logger with custom formatter."""
    # For httpx logger, use a custom formatter to ensure token masking
    httpx_logger = logging.getLogger('httpx')
    # Apply to all existing handlers
    for handler in httpx_logger.handlers:
        handler.setFormatter(MaskingFormatter(
            fmt='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
        ))
    # Also add the token filter as backup
    httpx_logger.addFilter(TokenFilter())


# Настройка логирования
def setup_logging(level: str):
    # Apply token filters before setting up basic config
    apply_token_filters()

    logging.basicConfig(
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        level=getattr(logging, level.upper())
    )

    # Apply httpx-specific token filter after basic config to ensure handlers exist
    setup_httpx_token_filter()

    return logging.getLogger(__name__)


import logging.config

# Configure logging with token masking at the module level
LOGGING_CONFIG = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'default': {
            '()': '__main__.MaskingFormatter' if __name__ == '__main__' else 'src.main.MaskingFormatter',
        },
        'standard': {
            'format': '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
        },
    },
    'handlers': {
        'default': {
            'level': 'INFO',
            'formatter': 'default',
            'class': 'logging.StreamHandler',
        },
    },
    'loggers': {
        'httpx': {
            'handlers': ['default'],
            'level': 'INFO',
            'propagate': False,
        },
        'telegram': {
            'handlers': ['default'],
            'level': 'INFO',
            'propagate': False,
        },
        'telegram.ext': {
            'handlers': ['default'],
            'level': 'INFO',
            'propagate': False,
        },
    }
}


# Apply the logging configuration at module level
def setup_global_logging():
    logging.config.dictConfig(LOGGING_CONFIG)
    # Apply filters as backup
    apply_token_filters()


# Set up logging globally when module loads
setup_global_logging()


class TelegramWebhookProxy:
    """Прокси для пересылки ВСЕХ типов Telegram обновлений на webhook"""

    def __init__(
        self,
        settings: Settings,
    ):
        self.settings = settings

        # Заголовки для webhook запросов
        self.headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'TelegramBot-Proxy/1.0',
        }

        if settings.secret_token:
            self.headers['X-Telegram-Bot-Api-Secret-Token'] = settings.secret_token

        # Initialize the webhook queue processor
        self.webhook_processor = WebhookQueueProcessor(
            target_webhook_url=settings.target_webhook_url,
            headers=self.headers,
            webhook_timeout=settings.webhook_timeout
        )

    def _get_message_type(self, update: Update) -> str:
        """Определяет тип сообщения для логирования"""
        if update.message:
            msg = update.message
            if msg.text:
                return f"text (len: {len(msg.text)})"
            elif msg.voice:
                return f"voice (duration: {msg.voice.duration}s, size: {msg.voice.file_size}B)"
            elif msg.document:
                return f"document ({msg.document.file_name}, size: {msg.document.file_size}B)"
            elif msg.photo:
                return f"photo (sizes: {len(msg.photo)})"
            elif msg.video:
                return f"video (duration: {msg.video.duration}s, size: {msg.video.file_size}B)"
            elif msg.audio:
                return f"audio ({msg.audio.file_name}, size: {msg.audio.file_size}B)"
            elif msg.video_note:
                return "video_note"
            elif msg.sticker:
                return f"sticker ({msg.sticker.emoji})"
            elif msg.animation:
                return "animation"
            elif msg.location:
                return "location"
            elif msg.contact:
                return "contact"
            elif msg.poll:
                return "poll"
            elif msg.dice:
                return "dice"
            else:
                return "unknown_message"
        elif update.callback_query:
            return "callback_query"
        elif update.inline_query:
            return "inline_query"
        elif update.edited_message:
            return "edited_message"
        elif update.channel_post:
            return "channel_post"
        else:
            return "other_update"

    async def forward_update(self, update: Update) -> Dict[str, Any]:
        """Пересылает обновление на webhook endpoint через очередь"""
        update_dict = update.to_dict()

        # Логируем тип и размер обновления
        message_type = self._get_message_type(update)
        update_size = len(str(update_dict).encode('utf-8'))

        if self.settings.console_json_output:
            import json
            print(json.dumps(update_dict, ensure_ascii=False, indent=2))
            # Ensure output is flushed immediately
            import sys
            sys.stdout.flush()

        # Проверка размера файла если указано ограничение
        if self.settings.max_file_size_mb and update.message:
            file_size = 0
            for attr in ['voice', 'document', 'video', 'audio', 'photo']:
                file_obj = getattr(update.message, attr, None)
                if file_obj:
                    if attr == 'photo':
                        file_size = file_obj[-1].file_size  # Берем самый большой размер
                    else:
                        file_size = file_obj.file_size
                    break

            if file_size and file_size > self.settings.max_file_size_mb * 1024 * 1024:
                logger.warning(
                    f"Обновление {update.update_id} пропущено: файл {file_size / 1024 / 1024:.1f}MB "
                    f"превышает лимит {self.settings.max_file_size_mb}MB"
                )
                return {"error": "file_too_large", "file_size_mb": file_size / 1024 / 1024}

        if self.settings.disable_webhook:
            logger.info(
                f"Вебхук отключен, обновление {update.update_id} ({message_type}, размер: {update_size / 1024:.2f} KB) только для логирования/вывода в консоль"
            )
            return {"status": "webhook_disabled", "update_id": update.update_id}

        logger.info(
            f"Добавление в очередь {update.update_id}: {message_type}, размер: {update_size / 1024:.2f} KB"
        )

        # Add webhook data to the queue for processing
        webhook_data = {
            'update_id': update.update_id,
            'update_dict': update_dict,
            'message_type': message_type
        }

        success = self.webhook_processor.add_webhook(webhook_data)

        if success:
            result = {"status": "queued", "update_id": update.update_id}
            logger.info(f"Обновление {update.update_id} добавлено в очередь для отправки")
        else:
            result = {"error": "queue_full", "update_id": update.update_id}
            logger.error(f"Не удалось добавить обновление {update.update_id} в очередь - очередь переполнена")

        # Return result immediately (non-blocking)
        return result

    async def handle_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Обработчик всех обновлений"""
        await self.forward_update(update)


async def shutdown_handler(app: Application, signal_: Optional[signal.Signals] = None):
    """Graceful shutdown"""
    if signal_:
        logger.info(f"Получен сигнал {signal_.name}...")
    await app.stop()
    await app.shutdown()


def create_proxy_bot(settings: Settings) -> Application:
    """Создает бота-прокси"""

    proxy = TelegramWebhookProxy(settings=settings)

    # Build the application with custom timeout for API calls
    # Using polling_timeout for read_timeout to ensure long polling works correctly
    app = (
        ApplicationBuilder()
        .token(settings.bot_token)
        .read_timeout(settings.polling_timeout + 5)  # Add buffer to polling timeout for safety
        .pool_timeout(settings.polling_timeout + 5)  # Add buffer to polling timeout for safety
        .get_updates_read_timeout(settings.polling_timeout + 5)  # Set specific timeout for get_updates
        .get_updates_connect_timeout(5)  # Connection timeout for get_updates
        .get_updates_pool_timeout(5)  # Pool timeout for get_updates
        .build()
    )

    # Добавляем обработчик для ВСЕХ типов обновлений
    app.add_handler(TypeHandler(Update, proxy.handle_update))

    # Настраиваем graceful shutdown
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda s=sig: asyncio.create_task(shutdown_handler(app, s)))

    return app


@click.command()
@click.option('--bot-token', envvar='BOT_TOKEN', help='Telegram bot token')
@click.option('--target-webhook-url', envvar='TARGET_WEBHOOK_URL', help='Target webhook URL')
@click.option('--secret-token', envvar='SECRET_TOKEN', default=None, help='Webhook secret token')
@click.option('--max-file-size-mb', envvar='MAX_FILE_SIZE_MB', default=None, type=int, help='Max file size in MB (set to 0 for no limit)')
@click.option('--log-level', envvar='LOG_LEVEL', default=None, help='Logging level')
@click.option('--polling-timeout', envvar='POLLING_TIMEOUT', default=None, type=int, help='Timeout for long polling (seconds Telegram waits for updates before responding, max 55 seconds due to Telegram API limits)')
@click.option('--webhook-timeout', envvar='WEBHOOK_TIMEOUT', default=None, type=int, help='Webhook request timeout in seconds')
@click.option('--disable-webhook', envvar='DISABLE_WEBHOOK', is_flag=True, help='Disable webhook transmission')
@click.option('--console-json-output', envvar='CONSOLE_JSON_OUTPUT', is_flag=True, help='Output updates to console in JSON format')
def main(bot_token, target_webhook_url, secret_token, max_file_size_mb, log_level, polling_timeout, webhook_timeout, disable_webhook, console_json_output):
    """Запуск бота с поддержкой параметров командной строки и переменных окружения"""

    # Override defaults with command-line arguments if provided
    # Environment variables are handled by click's envvar parameter
    if max_file_size_mb == 0:
        max_file_size_mb = None

    # Create settings by loading from env first, then override with command-line values
    # Load initial settings from environment/defaults
    settings = Settings()

    # Override with command line values if provided
    if bot_token:
        settings.bot_token = bot_token
    if target_webhook_url:
        settings.target_webhook_url = target_webhook_url
    if secret_token is not None:  # Allow empty string to override
        settings.secret_token = secret_token
    # Only override with command-line values if they were explicitly provided (not None)
    # This allows .env values to take precedence over the defaults in the Settings class
    if max_file_size_mb is not None:  # Only override if provided via command line
        settings.max_file_size_mb = None if max_file_size_mb == 0 else max_file_size_mb
    if log_level is not None:  # Only override if provided via command line
        settings.log_level = log_level
    if polling_timeout is not None:
        settings.polling_timeout = polling_timeout
    if webhook_timeout is not None:
        settings.webhook_timeout = webhook_timeout
    settings.disable_webhook = disable_webhook or settings.disable_webhook
    settings.console_json_output = console_json_output or settings.console_json_output

    # Apply token filters before setting up logging to catch early API calls
    apply_token_filters()

    # Настраиваем логирование
    global logger
    logger = setup_logging(settings.log_level)

    # Validate polling timeout against Telegram API limits (max 55 seconds)
    if settings.polling_timeout > 55:
        logger.warning(f"Polling timeout {settings.polling_timeout}s exceeds Telegram API maximum of 55 seconds, capping to 55s")
        settings.polling_timeout = 55

    application = create_proxy_bot(settings)

    logger.info("=" * 60)
    logger.info("Telegram Proxy Bot запущен")
    logger.info(f"Проксирование на: {mask_token_in_url(settings.target_webhook_url)}")
    logger.info(f"Ограничение файлов: {settings.max_file_size_mb}MB")
    logger.info(f"Log level: {settings.log_level}")
    logger.info(f"Polling timeout: {settings.polling_timeout}s")
    logger.info(f"Webhook timeout: {settings.webhook_timeout}s")
    logger.info(f"Вебхук отключен: {settings.disable_webhook}")
    logger.info(f"Вывод JSON в консоль: {settings.console_json_output}")
    logger.info("=" * 60)

    # Запускаем polling со всеми типами обновлений
    # The timeout parameter enables long polling - Telegram will hold the connection
    # for up to 'timeout' seconds waiting for new updates before responding
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
        close_loop=False,
        timeout=settings.polling_timeout  # Timeout for long polling (seconds Telegram waits for updates)
    )


# Apply token filters at the module level to ensure they're active before any HTTP requests
apply_token_filters()

if __name__ == '__main__':
    main()