FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot ./bot
RUN useradd -m bot && mkdir -p /app/data && chown bot /app/data
USER bot
VOLUME /app/data
EXPOSE 8080
CMD ["python", "-m", "bot"]
