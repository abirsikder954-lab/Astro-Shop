FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN useradd --create-home --shell /bin/bash botuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chown -R botuser:botuser /app

USER botuser

EXPOSE 8000
CMD ["sh", "-c", "python -m scripts.init_db && exec uvicorn app.web:app --host 0.0.0.0 --port ${PORT:-8000}"]

