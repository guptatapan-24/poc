# syntax=docker/dockerfile:1
# Build context: the repository root (the backend consumes the ADK from ../.. as a path dependency).
#   docker build -f marketops/backend/Dockerfile .
# Behind a TLS-intercepting proxy, pass its CA: --secret id=extra_ca,src=<ca.pem> (optional, never stored in the image).
FROM python:3.13-slim

RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export PIP_CERT=/run/secrets/extra_ca; fi; \
    pip install --no-cache-dir uv==0.11.32
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1

# the ADK itself (unchanged), then MarketOps' locked dependencies
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
COPY marketops/backend/pyproject.toml marketops/backend/uv.lock ./marketops/backend/
WORKDIR /src/marketops/backend
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca UV_NATIVE_TLS=1; fi; \
    uv sync --frozen --no-dev --no-install-project

COPY marketops/backend ./
ENV PATH="/src/marketops/backend/.venv/bin:$PATH" MARKETOPS_ADK_STATE_DIR=/data/adk
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
