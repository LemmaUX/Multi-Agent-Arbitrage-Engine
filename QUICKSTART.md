# Quick Start Guide

## 🚀 Getting Started in 5 Minutes

### 1. Install Dependencies

```bash
# Create virtual environment
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# Install packages
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure Credentials

```bash
# Copy environment template
cp .env.example .env

# Edit .env with your values
# Required: NEO4J_PASSWORD, VAULT_TOKEN
nano .env  # or your favorite editor
```

### 3. Start Infrastructure

```bash
# Start Redis, Neo4j, Vault with Docker
docker-compose up -d redis neo4j vault

# Verify services are running
docker-compose ps
```

### 4. Run Your First Agent

```bash
# Terminal 1: Scraping Agent
python -m agents.scraping_agent

# Terminal 2: Pricing Agent
python -m agents.pricing_agent

# Terminal 3: Execution Agent
python -m agents.execution_agent

# Terminal 4: Risk Agent
python -m agents.risk_agent
```

### 5. Monitor Performance

- **Grafana**: http://localhost:3000 (admin/admin)
- **Neo4j Browser**: http://localhost:7474 (neo4j/your_password)
- **Prometheus**: http://localhost:9090

---

## 📖 Next Steps

1. **Configure Marketplace Credentials**
   - Edit `config/secrets.yaml` with your API keys
   - Upload to Vault: `vault kv put secret/arbitrage/amazon @config/secrets.yaml`

2. **Add Scraping Targets**
   - Modify `agents/scraping_agent.py` main() function
   - Add SKUs and platform URLs

3. **Adjust Risk Parameters**
   - Edit `config/platforms.yaml`
   - Modify `min_profit`, `max_position_fraction`, etc.

4. **Run Backtests**
   - Open `notebooks/arbitrage_simulation.ipynb` in Jupyter
   - Execute cells to see performance metrics

5. **Deploy to Production**
   - Use `docker-compose up -d` for all services
   - Set up monitoring alerts
   - Enable proper secret management (Vault/AWS)

---

## 🆘 Troubleshooting

### Redis Connection Error
```bash
# Check if Redis is running
docker-compose logs redis

# Restart Redis
docker-compose restart redis
```

### Neo4j Authentication Failed
```bash
# Reset Neo4j password
docker-compose down
docker volume rm project1_neo4j_data
docker-compose up -d neo4j
```

### Playwright Not Installed
```bash
playwright install chromium
playwright install-deps chromium
```

### Import Errors
```bash
# Ensure PYTHONPATH is set
export PYTHONPATH="${PYTHONPATH}:$(pwd)"
```

---

## 📚 Learn More

- [Full README](README.md)
- [Architecture Diagram](README.md#architecture)
- [Configuration Guide](config/platforms.yaml)
- [API Documentation](docs/api.md) *(coming soon)*

---

## ⚠️ Before Trading Real Money

1. ✅ Test in sandbox/staging environments
2. ✅ Start with small capital ($1000-5000)
3. ✅ Monitor VaR and drawdown alerts
4. ✅ Understand marketplace ToS
5. ✅ Review all code thoroughly
6. ✅ Set up proper monitoring and logging
7. ✅ Have stop-loss procedures in place

**Remember: This is experimental software. Trade at your own risk.**
