# The browser bundle is portable. Run the compiler on the builder's native CPU.
FROM --platform=$BUILDPLATFORM node:24-alpine AS frontend
WORKDIR /build/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY app/ ./app/
COPY --from=frontend /build/ui/dist/ ./ui/dist/
USER 10001:10001
EXPOSE 8501
CMD ["uvicorn", "main:app", "--app-dir", "app", "--host", "0.0.0.0", "--port", "8501", "--no-access-log"]
