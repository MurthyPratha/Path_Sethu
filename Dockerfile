FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATHSETU_DB_PATH=/app/data/pathsetu.db

WORKDIR /app

COPY requirements.txt ./
# Air-gapped deployments: pre-populate ./wheelhouse and switch to:
#   pip install --no-index --find-links=/app/wheelhouse -r requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY config/ ./config/
COPY db/ ./db/
COPY adapters/ ./adapters/
COPY ml/ ./ml/
COPY solver/ ./solver/
COPY api/ ./api/
COPY workers/ ./workers/
COPY tests/ ./tests/
COPY run_pathsetu.py ./
COPY data/sample_fixtures/ ./data/sample_fixtures/
COPY artifacts/ ./artifacts/

EXPOSE 8000

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
