FROM python:3.11-slim

WORKDIR /app

# MSSQL ODBC & build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    unixodbc \
    unixodbc-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
ENV REDIS_HOST=redis
ENV REDIS_PORT=6379
ENV CHROMA_PATH=/app/vanna_storage
ENV DISABLE_LOCAL_TRANSLATOR=true

CMD ["python", "-u", "worker.py"]
