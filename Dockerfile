# syntax=docker/dockerfile:1.4

# Этап 1: Builder с uv
FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim as builder

WORKDIR /app

# Копируем файлы зависимостей
COPY pyproject.toml uv.lock ./

# Устанавливаем зависимости в --system режим (без venv)
RUN uv sync --frozen --no-dev

# Этап 2: Финальный образ
FROM python:3.11-slim-bookworm

# Настраиваем переменные окружения
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

WORKDIR /app

# Создаем непривилегированного пользователя
RUN groupadd -r botuser && useradd -r -g botuser botuser

# Копируем зависимости и код
COPY --from=builder --chown=botuser:botuser /app/.venv /app/.venv
COPY --chown=botuser:botuser src/ ./

# Переключаемся на непривилегированного пользователя
USER botuser

# Добавляем venv в PATH
ENV PATH="/app/.venv/bin:$PATH"

#EXPOSE 8080

CMD ["python", "main.py"]
