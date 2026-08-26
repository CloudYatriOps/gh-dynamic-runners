FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --uid 10001 --create-home controller
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN mkdir -p /app/logs && chown -R controller:controller /app
USER controller
EXPOSE 8080 9090
# ponytail: single worker + threads, because the reaper and the Prometheus port
# must be owned by exactly one process. The controller is I/O-bound (GitHub API
# and Docker API), so threads are the right lever. If webhook throughput ever
# outgrows one worker, move the reaper to its own process and switch
# prometheus_client to multiprocess mode before raising --workers.
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--timeout", "30", "--access-logfile", "-", "--error-logfile", "-", "app.main:app"]
