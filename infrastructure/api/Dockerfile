# banking-api image. BUILD FROM THE REPO ROOT (compose sets context: ..).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY infrastructure/api/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Only the banking application is packaged - never chaos/, experiments/ or agent code.
COPY banking/ /app/banking/

# Release revision baked into the image (Member 2's banking/version.py reads APP_REVISION and shows it
# on /health). 1.0.0 is the known-good build; the second build (1.1.0, see
# infrastructure/build_release_1_1_0.ps1) is the one the bad-deployment test uses.
ARG APP_REVISION=1.0.0
ENV APP_REVISION=${APP_REVISION}

RUN useradd --create-home appuser
USER appuser

EXPOSE 8000
CMD ["uvicorn", "banking.main:app", "--host", "0.0.0.0", "--port", "8000"]
