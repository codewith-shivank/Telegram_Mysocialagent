FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv/bot
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -u 10001 --create-home bot && mkdir private-data && chown bot:bot private-data
COPY requirements-telegram.txt .
RUN pip install --no-cache-dir -r requirements-telegram.txt && pip check
COPY *.py portal.html ./
USER 10001
CMD ["python","telegram_evidence.py"]

