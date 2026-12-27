# payment-worker image. BUILD FROM THE REPO ROOT (compose sets context: ..).
# This image only PACKAGES Member 2's root worker/worker.py and banking/ modules.
# There must never be a second implementation of worker logic in this file or folder.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY infrastructure/worker/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY worker/ /app/worker/
COPY banking/ /app/banking/

RUN useradd --create-home appuser
USER appuser

CMD ["python", "worker/worker.py"]
