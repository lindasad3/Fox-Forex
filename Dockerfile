FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY foxforex foxforex
COPY config config
# State (positions metadata, journal, KILL file) lives on a volume.
VOLUME ["/app/state"]
ENV PYTHONUNBUFFERED=1
# One step per hour; every position carries a server-side stop between steps.
CMD ["python", "-m", "foxforex.cli", "--config", "config/agent.toml", "loop", "--minutes", "60"]
