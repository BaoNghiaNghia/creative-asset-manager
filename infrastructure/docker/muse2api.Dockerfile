# syntax=docker/dockerfile:1
# Build only with upstream named context pinned to:
# https://github.com/www222fff/muse2api.git#e316a463756422d078cd30e493306ed86247e3a9
# Publish/review an immutable image digest before supplying it to Compose.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends chromium fonts-wqy-zenhei ca-certificates patch \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 muse
WORKDIR /app
COPY --from=upstream /pyproject.toml /README.md ./
COPY --from=upstream /src ./src
COPY muse2api-private-auth.patch /tmp/muse2api-private-auth.patch
# Verify the exact reviewed upstream blobs before applying the private patch.
RUN python -c 'import hashlib,pathlib; files={"src/muse2api/api/deps.py":"105b27ea856cac6fb110e9841f1d3de3164586e1","src/muse2api/api/routes/media.py":"2af299149fa453873502ad361020039176826a34"}; assert all(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\x00"+data).hexdigest()==expected for path,expected in files.items() for data in [pathlib.Path(path).read_bytes()])'
# Fail the build on any mismatch; never use the permissive upstream fallback.
RUN patch --batch --forward --fuzz=0 -p1 < /tmp/muse2api-private-auth.patch \
 && rm /tmp/muse2api-private-auth.patch \
 && pip install --no-cache-dir .

ENV MUSE2API_HOST=0.0.0.0 \
    MUSE2API_DATA_DIR=/app/data \
    MUSE2API_CHROMIUM_PATH=/usr/bin/chromium

RUN mkdir -p /app/data && chown -R muse:muse /app
USER muse
EXPOSE 18610
CMD ["muse2api"]
