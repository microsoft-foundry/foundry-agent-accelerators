# Pinned by digest; Dependabot (docker ecosystem) proposes updates.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY core ./core
COPY simulator ./simulator
ENV PYTHONUNBUFFERED=1 PORT=80
EXPOSE 80
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT} --no-access-log"]
