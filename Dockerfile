
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

RUN useradd --create-home --shell /bin/bash botuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chown -R botuser:botuser /app

USER botuser

EXPOSE 10000

CMD ["sh", "-c", "python -m scripts.init_db && exec uvicorn app.web:app --host 0.0.0.0 --port ${PORT:-10000}"]
