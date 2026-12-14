# Fake-CSP container image (guide Phase 10). One image runs the web service and the worker:
#   web:    uvicorn --factory csp.web.app:get_app --app-dir src --host 0.0.0.0 --port 8000
#   worker: python -m csp.integration.worker loop
# Built and pushed by the release process to the regional ECR repository (deploy/cloudformation/csp-registry.yaml).
# Configuration comes only from the environment and AWS Secrets Manager; the image holds no secret and no data.
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src/ src/
COPY contracts/ contracts/

# Run as an unprivileged user; the task definition also makes the root file system read-only.
RUN useradd --system --uid 10001 --no-create-home csp
USER 10001

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "--factory", "csp.web.app:get_app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
