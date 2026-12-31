# Only the disposable, offline admissions demo belongs in this image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    REGWATCH_DEMO=1 \
    REGWATCH_USE_LLM=0 \
    PORT=10000

WORKDIR /app
COPY requirements-demo.txt ./
RUN python -m pip install --no-cache-dir -r requirements-demo.txt

# Keep these literal paths in sync with .dockerignore. Never copy whole directories.
COPY regwatch/__init__.py regwatch/config.py regwatch/governance.py regwatch/graph.py \
     regwatch/llm.py regwatch/memory.py regwatch/observability.py regwatch/orchestrator.py \
     regwatch/reviewers.py regwatch/schemas.py ./regwatch/
COPY regwatch/agents/__init__.py regwatch/agents/action.py regwatch/agents/analysis.py \
     regwatch/agents/base.py regwatch/agents/critic.py regwatch/agents/monitoring.py ./regwatch/agents/
COPY data/policies.json ./data/
COPY data/real/sources.json ./data/real/
COPY data/real/sources/afm.json data/real/sources/amf.json data/real/sources/bafin.json \
     data/real/sources/cnmv.json data/real/sources/eba.json data/real/sources/esma.json ./data/real/sources/
COPY ui/__init__.py ui/demo.py ui/server.py ./ui/
COPY ui/static/app.js ui/static/index.html ui/static/styles.css ./ui/static/

# Application files stay root-owned. Only temporary session storage needs writes.
USER 10001:10001
EXPOSE 10000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import json,os,sys,urllib.request; url='http://127.0.0.1:'+os.environ['PORT']+'/api/health'; h=json.load(urllib.request.urlopen(url, timeout=3)); sys.exit(h['status'] != 'ok' or not h['demo_mode'])"

# Refuse a shared workspace. exec replaces the shell; session state needs one worker.
CMD ["sh", "-c", "test \"$REGWATCH_DEMO\" = 1 && test \"$REGWATCH_USE_LLM\" = 0 && exec python -m uvicorn ui.server:app --host 0.0.0.0 --port \"$PORT\" --workers 1 --no-access-log"]
