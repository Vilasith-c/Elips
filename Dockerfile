FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DRIFTGUARD_DISABLE_DOCS=1

RUN adduser --disabled-password --gecos "" driftguard
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir ".[fast]" && chown -R driftguard:driftguard /app
USER driftguard

EXPOSE 8000
CMD ["driftguard", "serve", "--host", "0.0.0.0", "--port", "8000"]
