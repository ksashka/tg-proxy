# Telegram Bot Proxy

This is a Telegram bot proxy that receives updates via polling and forwards them to a webhook endpoint. It allows you to easily transition from the polling method to webhooks or test webhook functionality locally without exposing your server to the internet.

## Project Structure

The project follows a clean architecture with the main application logic in `src/main.py`. Key files include:
- `src/main.py` - The main application entry point
- `src/webhook_queue.py` - Queue-based webhook processing with threading
- `Dockerfile` - Containerization configuration
- `docker-compose.yml` - Docker Compose setup for easy deployment
- `pyproject.toml` - Project dependencies and metadata
- `.env` - Environment configuration (not included in repository)

## Features

- Receives all types of Telegram updates (messages, photos, videos, documents, voice messages, stickers, etc.)
- Forwards updates to a specified webhook endpoint using a queue-based system
- Supports secret tokens for webhook security
- Configurable file size limits
- Detailed logging
- Graceful shutdown handling
- Async implementation for optimal performance
- Producer-consumer threading model for webhook processing
- Non-blocking webhook transmission for improved performance

## Requirements

- Python 3.8+
- Telegram Bot Token (get one from [@BotFather](https://t.me/BotFather))

## Installation

### Using uv (recommended)

1. Clone the repository or create the project structure
2. Install dependencies using uv:

```bash
# Установка uv (если еще не установлен)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Создание виртуального окружения и установка зависимостей
uv venv
uv sync
```

3. Run the bot in development mode:

```bash
source .venv/bin/activate
python src/main.py
```

4. Update dependencies (when needed):

```bash
uv add <package>
uv lock
```

5. Run linters and formatters:

```bash
uv run ruff check .
uv run black .
```

### Using pip

Alternatively, you can use pip to install the dependencies:

```bash
pip install -r requirements.txt
```

## Configuration

Create a `.env` file in the project root with the following variables:

```env
BOT_TOKEN=your_bot_token_here
TARGET_WEBHOOK_URL=https://your-server.com/webhook
SECRET_TOKEN=your_secret_token_here  # Optional
MAX_FILE_SIZE_MB=50  # Optional, set to None for no limit
LOG_LEVEL=INFO
POLLING_TIMEOUT=10  # Timeout for long polling (seconds Telegram waits for updates before responding)
WEBHOOK_TIMEOUT=60  # Webhook request timeout in seconds
DISABLE_WEBHOOK=false  # Optional, set to true to disable webhook transmission
CONSOLE_JSON_OUTPUT=false  # Optional, set to true to output updates to console in JSON format
```

## Usage

### Using Environment Variables

Run the bot proxy with environment variables (from .env file):

```bash
python src/main.py
```

### Using Command-Line Arguments

The bot supports command-line arguments that override environment variables:

```bash
python src/main.py --bot-token "your_bot_token" --target-webhook-url "https://your-server.com/webhook" --disable-webhook --console-json-output
```

### Available Command-Line Options

| Option | Environment Variable | Description |
|--------|----------------------|-------------|
| `--bot-token TEXT` | `BOT_TOKEN` | Telegram bot token |
| `--target-webhook-url TEXT` | `TARGET_WEBHOOK_URL` | Target webhook URL |
| `--secret-token TEXT` | `SECRET_TOKEN` | Webhook secret token |
| `--max-file-size-mb INTEGER` | `MAX_FILE_SIZE_MB` | Max file size in MB (set to 0 for no limit) |
| `--log-level TEXT` | `LOG_LEVEL` | Logging level |
| `--polling-timeout INTEGER` | `POLLING_TIMEOUT` | Timeout for long polling (seconds Telegram waits for updates before responding, max 55 seconds due to Telegram API limits) |
| `--webhook-timeout INTEGER` | `WEBHOOK_TIMEOUT` | Webhook request timeout in seconds |
| `--disable-webhook` | `DISABLE_WEBHOOK` | Disable webhook transmission |
| `--console-json-output` | `CONSOLE_JSON_OUTPUT` | Output updates to console in JSON format |

Command-line arguments take precedence over environment variables.

## Docker Deployment

The project includes Docker support for easy deployment.

### Prerequisites

Before building the Docker image, ensure you have:
- Docker installed
- A valid `.env` file in the project root with required environment variables

### Build and run with Docker:

```bash
# Build the image
docker build -t telegram-proxy-bot .

# Run the container
docker run -d --env-file .env --name telegram-proxy telegram-proxy-bot
```

### Build and run with Docker Compose:

```bash
# Run with docker-compose
docker-compose up -d

# View logs
docker logs -f telegram-proxy
```

### Docker Compose setup

The project includes a `docker-compose.yml` file that:
- Builds the image automatically
- Sets proper restart policies
- Configures logging limits
- Loads environment variables from `.env` file
- Sets resource limits for the container (memory: 512MB max, 128MB reserved)

## Webhook Endpoint Format

Your webhook endpoint will receive the same JSON structure that Telegram Bot API sends. Example for a text message:

```json
{
  "update_id": 123456789,
  "message": {
    "message_id": 42,
    "from": {
      "id": 123456789,
      "is_bot": false,
      "first_name": "User",
      "username": "username",
      "language_code": "en"
    },
    "chat": {
      "id": 123456789,
      "first_name": "User",
      "username": "username",
      "type": "private"
    },
    "date": 1234567890,
    "text": "Hello, world!"
  }
}
```

## How It Works

1. The proxy bot polls updates from Telegram using the Bot API
2. Each received update is converted to JSON format
3. The update is added to a processing queue using a producer-consumer threading model
4. In a separate thread, the queue consumer processes webhook requests asynchronously
5. The webhook response is logged but doesn't affect the bot's operation
6. Retry logic handles failed webhook requests for improved reliability

## Queue-Based Architecture

The webhook processing system now uses a queue-based architecture with the following components:

- **Producer**: The main application thread that receives updates and adds them to the queue
- **Queue**: A thread-safe queue that buffers update data between the producer and consumer
- **Consumer**: A background thread that processes updates from the queue and sends them via HTTP requests
- **Thread Pool**: Async HTTP client that handles webhook requests in the background

This architecture provides:
- Non-blocking update processing
- Improved performance under high load
- Better resource utilization
- Retry mechanisms for failed requests
- Isolation between update reception and webhook transmission

## Security Considerations

- Always use HTTPS for your webhook endpoint in production
- Use a secret token to secure your webhook endpoint
- Validate the `X-Telegram-Bot-Api-Secret-Token` header on your webhook server
- Implement rate limiting on your webhook server to prevent abuse

## Troubleshooting

- Check logs for error messages if updates aren't being forwarded
- Verify that your webhook endpoint returns a 200 status code
- Ensure your bot token is correct and the bot is not blocked
- If using file size limits, check that large files are not being blocked
- If you encounter Docker build errors such as `COPY --chown=botuser:botuser bot.py ./` resulting in `"/bot.py": not found`, ensure you're using the correct file name in the Dockerfile. The project uses `main.py` as the entry point file.

## Important Notes

### Telegram API Timeout Limitation

The Telegram Bot API has a maximum timeout limit of 55 seconds for the `getUpdates` method. When you set a `--polling-timeout` value greater than 55 seconds (or set `POLLING_TIMEOUT` environment variable to a value greater than 55), the application will automatically cap this value to 55 seconds and log a warning. This ensures compatibility with Telegram's API requirements while providing feedback to the user about the limitation.

For optimal performance, it's recommended to set the polling timeout to a value less than 55 seconds (e.g., 30 seconds) to allow for proper long polling behavior without hitting the API limit.

## Contributing

Feel free to submit issues and pull requests for improvements or bug fixes.