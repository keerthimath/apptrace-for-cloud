# Hosted AppTrace. Build from the repository's root:
#   docker build -f hosted/Dockerfile -t apptrace-hosted .
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APPTRACE_DATA=/reports PORT=8000
WORKDIR /app
COPY requirements.txt requirements-hosted.txt ./
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements-hosted.txt \
 && useradd --system --uid 10001 --no-create-home apptrace \
 && install -d -o apptrace -m 700 /reports
COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY config/child-types.json config/
COPY src/ src/
COPY --from=web /web/dist web/dist
COPY --from=web /web/dist-offline web/dist-offline
USER 10001
EXPOSE 8000
CMD ["python", "src/hosted_server.py"]
