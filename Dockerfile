FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "fastapi<0.130" "uvicorn<0.40"
COPY lantern ./lantern
ENV LANTERN_SERVICE=1 LANTERN_DB=/app/var/lantern.db
RUN mkdir -p /app/var
EXPOSE 8000
CMD ["uvicorn", "lantern.api:app", "--host", "0.0.0.0", "--port", "8000"]
