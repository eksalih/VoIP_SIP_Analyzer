.PHONY: up down restart logs build setup backup restore test test-backend typecheck-frontend clean help

help:
	@echo "Magicalsip — available commands:"
	@echo ""
	@echo "  make setup    - First-time setup (checks Docker, builds, starts everything)"
	@echo "  make up       - Start the stack (docker compose up -d)"
	@echo "  make down     - Stop the stack"
	@echo "  make restart  - Restart the stack"
	@echo "  make logs     - Follow logs from all containers"
	@echo "  make build    - Rebuild containers"
	@echo "  make backup   - Write a database backup to data/backups"
	@echo "  make restore  - Restore one: make restore FILE=data/backups/<backup>.zip"
	@echo "  make test     - Run the backend test suite"
	@echo "  make clean    - Remove containers, volumes, and build artifacts"
	@echo ""

setup:
	./setup.sh

up:
	docker compose up -d

down:
	docker compose down

restart:
	docker compose restart

logs:
	docker compose logs -f

build:
	docker compose up --build -d

backup:  ## Write a database backup to data/backups
	docker compose exec backend python -m app.services.backup create

restore:  ## Restore the database: make restore FILE=data/backups/<backup>.zip
	@test -n "$(FILE)" || (echo "Usage: make restore FILE=data/backups/<backup>.zip"; exit 1)
	@read -p "This replaces the current database (a copy is kept next to it). Continue? [y/N] " a; [ "$$a" = y ]
	docker compose stop backend capture
	docker compose run --rm --no-deps backend python -m app.services.backup restore $(FILE)
	@echo "Start the app again with: make up   (add --profile capture if you capture live)"

test: test-backend

test-backend:
	cd backend && pip install -q -r requirements-dev.txt --break-system-packages 2>/dev/null || pip install -q -r requirements-dev.txt; \
	pytest -v

typecheck-frontend:
	cd frontend && npm install --silent && npx tsc --noEmit

clean:
	docker compose down -v
	find . -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	rm -rf frontend/dist frontend/node_modules
	rm -f backend/data/voip_analyzer.db
