FROM python:3.12-slim

WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Claude Code (für den Abo-Zugang zum Frontier-Modell, nur persönliche Demo-Nutzung)
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm ca-certificates \
    && npm install -g @anthropic-ai/claude-code \
    && npm cache clean --force && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY gateway/ /srv/gateway/

EXPOSE 9000
CMD ["uvicorn", "gateway.main:app", "--host", "0.0.0.0", "--port", "9000"]
