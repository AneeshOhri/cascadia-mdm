FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATABASE_PATH=/app/state/cascadia.db
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home appuser
COPY app ./app
COPY data ./data
RUN mkdir -p /app/state && chown -R appuser:appuser /app
USER appuser
EXPOSE 8000
CMD ["sh", "-c", "python -m app.ingest --data-dir ./data --tenant ${DEFAULT_TENANT:-cascadia-demo} && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
