# MammoAI · imagen de la aplicación (web Streamlit y API FastAPI), inferencia en CPU.
# El modelo (.pth), las imágenes y los estudios NO van dentro de la imagen: se montan como volúmenes
# (ver docker-compose.yml). Así la imagen no contiene datos ni secretos.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Certificados raíz extra (antivirus o proxy que inspeccionan HTTPS). Ver docker/certs/LEEME.txt.
COPY docker/certs/ /usr/local/share/ca-certificates/extra/
RUN update-ca-certificates
ENV PIP_CERT=/etc/ssl/certs/ca-certificates.crt     REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt     SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

# PyTorch para CPU (más liviano que la versión con CUDA) y luego el resto de dependencias.
COPY requirements.txt .
# En pasos separados para bajar el pico de memoria durante la construcción.
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch torchvision
RUN pip install --upgrade "setuptools>=84.1.0"
RUN grep -vE "^(torch|torchvision|setuptools)" requirements.txt > /tmp/req.txt \
    && pip install -r /tmp/req.txt

COPY . .

# Usuario sin privilegios (no se ejecuta como root).
RUN useradd --create-home --uid 1000 mammoai \
    && mkdir -p /app/storage /app/logs /app/outputs /app/models \
       /app/data/raw /app/data/processed /app/data/splits /app/data/dicom_incoming \
    && chown -R mammoai:mammoai /app
USER mammoai

EXPOSE 8501 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4)" || exit 1

CMD ["python", "scripts/arranque_nube.py", "--server.address", "0.0.0.0", "--server.port", "8501", "--server.headless", "true"]
