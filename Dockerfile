FROM python:3.13-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[api]"

COPY comed_day_ahead_hourly_pricing.csv comed_realtime_hourly_pricing.csv /data/
ENV LP_BESH_PRICE_DIR=/data

RUN useradd --no-create-home --shell /usr/sbin/nologin appuser
USER appuser

EXPOSE 8000
CMD ["uvicorn", "lp_besh.api:app", "--host", "0.0.0.0", "--port", "8000"]
