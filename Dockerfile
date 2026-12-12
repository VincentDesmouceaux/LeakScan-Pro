FROM python:3.13-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    tor ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

COPY leakscan/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY leakscan /app/leakscan
COPY docker/start.sh /app/start.sh
RUN chmod +x /app/start.sh

ENV PORT=6500
EXPOSE 6500

CMD ["sh", "/app/start.sh"]
