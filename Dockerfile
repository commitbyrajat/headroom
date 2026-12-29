ARG HEADROOM_IMAGE=ghcr.io/headroomlabs-ai/headroom:0.44.0
FROM ${HEADROOM_IMAGE}
USER root
WORKDIR /opt/headroom-pii
COPY pyproject.toml README.md ./
COPY headroom_pii ./headroom_pii
RUN pip install --no-cache-dir .
RUN useradd --create-home --uid 10001 pii
RUN install -d -o pii -g pii /var/cache/headroom/huggingface
USER pii
ENV HEADROOM_PII_HOST=0.0.0.0 HEADROOM_PII_PORT=8788 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8788
ENTRYPOINT ["headroom-pii"]
