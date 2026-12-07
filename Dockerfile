FROM python:3.15-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd -r -s /usr/sbin/nologin appuser \
    && mkdir -p /app/db && chown appuser:appuser /app/db

COPY app ./app
COPY data/sample_work_orders.csv ./data/sample_work_orders.csv

USER appuser
ENV DB_PATH=/app/db/work_orders.db
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
