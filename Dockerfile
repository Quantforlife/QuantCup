FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 VYRON_DATA=/data PORT=8000
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt orjson
COPY . .
RUN useradd -m vyron && mkdir /data && chown vyron /data
USER vyron
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s CMD python -c "import urllib.request,os;urllib.request.urlopen('http://localhost:'+os.environ.get('PORT','8000')+'/health')"
# ONE process only: the engine lives in memory. Do not add --workers or scale to >1 replica.
CMD ["python", "-m", "server.app"]
