FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    PATHSETU_DB_PATH=/app/data/pathsetu.db

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
# Air-gapped deployments: pre-populate ./wheelhouse and switch to:
#   pip install --no-index --find-links=/app/wheelhouse -r backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY tests/ ./tests/
COPY pytest.ini ./
COPY run_pathsetu.py ./
COPY data/sample_fixtures/ ./data/sample_fixtures/
COPY artifacts/ ./artifacts/

EXPOSE 8000

CMD ["uvicorn", "api.main:app", "--app-dir", "backend", "--host", "0.0.0.0", "--port", "8000"]
