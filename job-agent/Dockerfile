FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright HOME=/tmp
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# libatomic1: Playwright's own Node.js needs it and the slim image does not have it
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
 && python -m playwright install --with-deps --only-shell chromium \
 && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /data && chown 1000:1000 /data
COPY app ./app
USER 1000:1000
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request as u; u.urlopen('http://localhost:8000/health', timeout=4)"
CMD ["python", "-m", "app.main"]
