# TradeGuard backend (FastAPI trading engine). Built and run by Railway.
# Python 3.9 matches the version the test suite runs on.
FROM python:3.9-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_CACHE_DIR=/data

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN mkdir -p /data

# Railway sets $PORT and terminates HTTPS in front of the app; trust its proxy headers
# so client addresses are the real ones.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
