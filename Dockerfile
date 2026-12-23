FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot ./bot
RUN useradd --uid 1000 bot && mkdir data && chown bot data
USER bot
VOLUME /app/data
CMD ["python", "-m", "bot"]
