FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml alembic.ini ./
COPY app ./app
RUN pip install --no-cache-dir . \
    && useradd --create-home bot \
    && mkdir data && chown bot data
USER bot
CMD ["sh", "-c", "alembic upgrade head && exec python -m app.main"]
