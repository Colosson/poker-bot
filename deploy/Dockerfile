FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "psycopg[binary]==3.2.10"
COPY storage/__init__.py storage/events.py ./storage/
COPY deploy/__init__.py deploy/ingest.py ./deploy/
USER 65534:65534
EXPOSE 8080
CMD ["python", "-B", "-m", "deploy.ingest"]
