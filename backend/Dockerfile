# ── Stage 1: install the Python packages into a virtual environment ─────────────
FROM python:3.12-slim-bookworm AS build

WORKDIR /app
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ── Stage 2: the runtime image (no compilers, no test packages) ─────────────────
FROM python:3.12-slim-bookworm

# tshark is OPTIONAL and not installed by default -- the app uses Scapy as its
# primary PCAP parser, which has no external binary dependency. Build with
# `docker build --build-arg INSTALL_TSHARK=true .` if you want to enable the
# optional PyShark backend (SIP_PARSER_BACKEND=pyshark) for its deeper
# protocol decoding on top of Scapy's regex-based parser.
ARG INSTALL_TSHARK=false

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpcap0.8 \
    curl \
    && if [ "$INSTALL_TSHARK" = "true" ]; then \
         echo "wireshark-common wireshark-common/install-setuid boolean true" | debconf-set-selections \
         && apt-get install -y --no-install-recommends tshark \
         && dpkg-reconfigure -f noninteractive wireshark-common; \
       fi \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

COPY --from=build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY . .
RUN mkdir -p /app/data && chown -R app:app /app/data && sed -i 's/\r$//' /app/docker-entrypoint.sh && chmod +x /app/docker-entrypoint.sh

EXPOSE 8000

# The entrypoint starts as root only long enough to fix the ownership of the data
# folder, then runs the app as the unprivileged "app" user (see docker-entrypoint.sh).
ENTRYPOINT ["/app/docker-entrypoint.sh"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
