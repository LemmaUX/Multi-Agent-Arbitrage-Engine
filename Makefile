# Makefile for Multi-Agent Arbitrage Engine

.PHONY: help install install-dev test lint format docker-up docker-down clean

help:
	@echo "Multi-Agent Arbitrage Engine - Available Commands:"
	@echo ""
	@echo "  make install       - Install production dependencies"
	@echo "  make install-dev   - Install development dependencies"
	@echo "  make test          - Run test suite with coverage"
	@echo "  make lint          - Run code quality checks (ruff, mypy)"
	@echo "  make format        - Format code with black"
	@echo "  make docker-up     - Start all services with Docker Compose"
	@echo "  make docker-down   - Stop all Docker services"
	@echo "  make docker-logs   - View Docker logs"
	@echo "  make clean         - Remove cache and build artifacts"
	@echo "  make run-scraping  - Run scraping agent locally"
	@echo "  make run-pricing   - Run pricing agent locally"
	@echo "  make run-execution - Run execution agent locally"
	@echo "  make run-risk      - Run risk agent locally"

install:
	pip install -r requirements.txt

install-dev:
	pip install -r requirements.txt
	pip install -e ".[dev,test,notebook]"

test:
	pytest tests/ -v --cov=agents --cov=core --cov-report=html --cov-report=term-missing

lint:
	ruff check agents/ core/
	mypy agents/ core/

format:
	black agents/ core/ tests/

docker-up:
	docker-compose up -d
	@echo "✅ Services started. Access Grafana at http://localhost:3000"
	@echo "✅ Neo4j Browser at http://localhost:7474"

docker-down:
	docker-compose down

docker-logs:
	docker-compose logs -f

docker-rebuild:
	docker-compose down
	docker-compose build --no-cache
	docker-compose up -d

clean:
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete
	find . -type d -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name "htmlcov" -exec rm -rf {} + 2>/dev/null || true
	rm -rf build/ dist/ .coverage

run-scraping:
	python -m agents.scraping_agent

run-pricing:
	python -m agents.pricing_agent

run-execution:
	python -m agents.execution_agent

run-risk:
	python -m agents.risk_agent

playwright-install:
	playwright install chromium
	playwright install-deps chromium

setup: install playwright-install
	@echo "✅ Setup complete! Run 'make docker-up' to start services."
