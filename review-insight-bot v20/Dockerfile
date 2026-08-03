FROM python:3.11-slim

WORKDIR /app

# Установка системных зависимостей (для wordcloud, matplotlib, lightanon)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libfreetype6-dev \
    libpng-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Создаём директории для данных
RUN mkdir -p data/vaults data

EXPOSE ${WEBHOOK_PORT:-8080}

CMD ["python", "-m", "src.main"]