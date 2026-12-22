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

# Neutral release label (shown in container metadata). Keep it neutral: no words that
# reveal a test scenario, because inspect_container() exposes image metadata.
ARG APP_RELEASE=1.0.0
ENV APP_RELEASE=${APP_RELEASE}

# Release profile baked into the image. "standard" is the known-good build (1.0.0). The second
# build (1.1.0, see infrastructure/build_release_1_1_0.ps1) is made with a different profile that
# Member 2's code reads from RELEASE_PROFILE. Neutral names on purpose.
ARG RELEASE_PROFILE=standard
ENV RELEASE_PROFILE=${RELEASE_PROFILE}

RUN useradd --create-home appuser
USER appuser

EXPOSE 8000
# ASSUMPTION (confirm with Member 2): FastAPI app object `app` in banking/main.py with GET /health.
CMD ["uvicorn", "banking.main:app", "--host", "0.0.0.0", "--port", "8000"]
