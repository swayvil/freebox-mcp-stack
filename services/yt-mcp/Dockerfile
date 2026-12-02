FROM python:3.12-slim

# Runtime JavaScript requis par yt-dlp pour YouTube
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

WORKDIR /app
COPY --chmod=644 requirements.txt .
RUN pip install --no-cache-dir --upgrade -r requirements.txt

COPY --chmod=644 server.py .

RUN useradd -m -u 1000 app && mkdir -p /data && chown app /data
USER app

EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["python", "server.py"]
