FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY dashboard ./dashboard
COPY web ./web
COPY eval ./eval
COPY data/sop ./data/sop

# Jalan sebagai user biasa; DB SQLite dan log ditulis ke /srv/state (volume), terpisah dari data/sop di image
RUN useradd --create-home appuser && mkdir -p /srv/state && chown -R appuser /srv
USER appuser

EXPOSE 8000 8501

# Default: API. Dashboard dijalankan oleh service lain di docker-compose.yml.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
