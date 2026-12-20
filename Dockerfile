FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY scripts/ scripts/
COPY dashboard/offline.* dashboard/
COPY dashboard/tokens.css dashboard/
COPY categories.json .

RUN mkdir -p dashboard/data work

EXPOSE 8765

CMD ["python", "scripts/offline_server.py"]
