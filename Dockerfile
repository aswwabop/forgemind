FROM python:3.12-slim AS builder
WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src/forgemind/ src/forgemind/
RUN python -m pip wheel --no-cache-dir --no-deps --wheel-dir /wheels .

FROM python:3.12-slim
COPY --from=builder /wheels/ /wheels/
RUN python -m pip install --no-cache-dir --no-index --no-deps /wheels/*.whl \
    && rm -r /wheels \
    && mkdir /data && chown 10001:10001 /data
WORKDIR /data
USER 10001:10001

# Probe the loopback listener without sending operator credentials.
HEALTHCHECK --interval=15s --timeout=4s --start-period=5s --retries=3 \
    CMD ["python", "-c", "from http.client import HTTPConnection; c = HTTPConnection('127.0.0.1', 8765, timeout=2); c.request('GET', '/v1/tasks/health'); raise SystemExit(c.getresponse().status != 401)"]
ENTRYPOINT ["forgemind"]
CMD ["--db", ":memory:", "design a cache layer"]
