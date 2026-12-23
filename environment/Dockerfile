# Reproducible grading environment for Harbor task #17069.
# Build context: repository root.  docker build -f environment/Dockerfile -t clawhunt-17069 .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /task

COPY environment/requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir -r /tmp/requirements.txt

COPY . /task

# The task runtime itself (app/) uses only the Python 3.12 standard library + sqlite3
# and needs no network.  The pinned packages above are grading-time tools only.
CMD ["sh", "scripts/run.sh"]
