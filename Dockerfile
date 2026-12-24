FROM python:3.12-slim
WORKDIR /app
COPY requirements-service.txt .
RUN pip install --no-cache-dir -r requirements-service.txt && useradd --uid 10001 --no-create-home lantern && install -d -o lantern /data
COPY lantern ./lantern
ENV LANTERN_SERVICE=1 LANTERN_DB=/data/lantern.db LANTERN_AUTH=keys PYTHONUNBUFFERED=1
USER lantern
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/ready', timeout=2)"]
CMD ["uvicorn", "lantern.api:app", "--host", "0.0.0.0", "--port", "8000"]
