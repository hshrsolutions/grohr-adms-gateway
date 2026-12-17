# grohr-adms-gateway — container image (linux/amd64, linux/arm64).
#   docker run -d --name adms -p 8090:8090 -v adms-data:/data --restart unless-stopped \
#     ghcr.io/hshrsolutions/grohr-adms-gateway:0.2.0
# First run:  docker run --rm -it -v adms-data:/data ghcr.io/hshrsolutions/grohr-adms-gateway:0.2.0 \
#               init --config /data/config.json --server https://app.grosuite.in --connector <name> --device <SERIAL>
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 GROHR_ADMS_CONFIG=/data/config.json
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY packaging/constraints.txt packaging/constraints.txt
COPY grohr_adms_gateway ./grohr_adms_gateway
RUN pip install --no-cache-dir -c packaging/constraints.txt . \
 && useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin adms \
 && mkdir -p /data && chown adms:adms /data
USER adms
VOLUME ["/data"]
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import json,urllib.request,os;p=json.load(open(os.environ['GROHR_ADMS_CONFIG'])).get('listen_port',8090);urllib.request.urlopen(f'http://127.0.0.1:{p}/healthz',timeout=4)"
ENTRYPOINT ["grohr-adms-gateway"]
CMD ["run"]
