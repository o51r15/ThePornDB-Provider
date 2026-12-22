FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tpdb_provider/ ./tpdb_provider/
COPY wsgi.py .
# The repair tool ships inside the image, so fixing a library of stubs
# needs no checkout: docker exec tpdb-provider python3 tools/rematch_unmatched.py
COPY tools/ ./tools/

RUN useradd --create-home --uid 1000 tpdb
USER tpdb

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3).status==200 else 1)"

# One worker, many threads - deliberately.
#
# The response cache lives in this process. A second worker is a second
# cache with its own misses, so two workers roughly halve the hit rate and
# double the upstream calls. On a scene library that matters more than
# anywhere else: the cheap, highly reused entries are the /sites/{id}
# records every scene in a site shares, and splitting the cache splits
# those too.
#
# Plex's concurrency during a scan is I/O-bound waiting on ThePornDB, which
# threads cover, so there is nothing a second worker buys back. 24 of them,
# because a lookup waiting its turn under the rate limit (pacing.py) holds one.
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "24", \
     "--access-logfile", "-", "wsgi:app"]
