FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir -e .
EXPOSE 8000
CMD ["uvicorn", "stockcast.service:app", "--host", "0.0.0.0", "--port", "8000"]
