FROM python:3.13-slim
WORKDIR /app
COPY license_server/requirements.txt /app/license_server/requirements.txt
RUN pip install --no-cache-dir -r /app/license_server/requirements.txt && useradd -u 10001 -m license && mkdir /data && chown license /data
COPY license_server /app/license_server
COPY sb_migrate /app/sb_migrate
USER license
ENV YD_LICENSE_HOME=/data YD_BIND=0.0.0.0
CMD ["python", "-m", "license_server.server"]
