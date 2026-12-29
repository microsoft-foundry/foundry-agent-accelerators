# Pinned by digest; Dependabot (docker ecosystem) proposes updates.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY core ./core
COPY simulator ./simulator
ENV PYTHONUNBUFFERED=1 PORT=80
EXPOSE 80
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT} --no-access-log"]
