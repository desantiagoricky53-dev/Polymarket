FROM python:3.11-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy code only — .env and .pem files stay out of the image
COPY *.py ./

EXPOSE 8501

CMD ["python", "bot.py"]
