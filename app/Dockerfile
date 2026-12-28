FROM python:3.12-slim

# LibreDWG (dwg2dxf) ist optional; fehlt das Paket, werden DWG-Dateien als "nicht konvertiert" markiert.
RUN apt-get update \
    && (apt-get install -y --no-install-recommends libredwg-tools || true) \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && (pip install --no-cache-dir ifcopenshell || echo "ifcopenshell nicht verfügbar – IFC wird nur als Metadaten erfasst")
COPY app ./app
COPY static ./static

EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
