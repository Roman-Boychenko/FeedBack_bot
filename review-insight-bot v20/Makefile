.PHONY: venv install run test docker-build docker-up docker-down docker-logs

venv:
	python3 -m venv .venv
	@echo "Готово. Активируйте окружение: source .venv/bin/activate (Linux/macOS) или .venv\\Scripts\\activate (Windows)"

install:
	pip install -r requirements.txt

run:
	python -m src.main

test:
	pytest -v

docker-build:
	docker compose build

docker-up:
	docker compose up -d --build

docker-down:
	docker compose down

docker-logs:
	docker compose logs -f bot
