# Premier  Upload de mon projet BPMN
https://github.com/hmartinot13-a11y/agent_bpmn.git

## 1. Initialiser le dépôt local sur la branche main
git init -b main
## 2. Vérifier quels fichiers seront suivis (vérifiez que .env et node_modules N'APPARAISSENT PAS)
git status
## 3. Ajouter tous les fichiers autorisés et créer le premier commit
git add .
git commit -m "Initial commit: agent_bpmn architecture (React, FastAPI, pgvector, MCP)"
## 4. Relier votre dépôt local à GitHub et envoyer le code
git remote set-url origin https://github.com/hmartinot13-a11y/agent_bpmn.git
git push -u origin main

# comment Deployer l'application
## create virtual env to install lib
python -m venv .venv
## activate env
source .venv/Scripts/activate
## install lib
python -m pip install "psycopg[binary]"

# check install
python -c "import psycopg; print(psycopg.__version__)"
$ which python
echo "$VIRTUAL_ENV"

# Test DB
docker exec -it pgvector-db psql -U HMAR -d postgres -c "CREATE DATABASE vectordb;"
docker exec -it pgvector-db psql -U HMAR -d vectordb -c "CREATE EXTENSION IF NOT EXISTS vector;"
python testDB.py
# stop pgvector and remove it
docker stop pgvector-db && docker rm pgvector-db

# start docker desktop
## build the app and to run it
docker compose --env-file agents/agent_bpmn/.env -f agents/agent_bpmn/docker-compose.yml up -d --build
## checking - lister les containers / observer les logs / 
docker ps -a
docker logs <nom_du_conteneur>
curl -N -v -H "Accept: text/event-stream" http://localhost:8001/sse

# to view/start client
http://localhost:3000/

# to view FAST API Back-end (instanciate gemini CLI)
http://localhost:8000/

# to view MCP
# http://mcp-bpmn:8001/sse
http://localhost:8001/sse
http://localhost:8000/docs # les APIs description swagger

# to view n8n (optional for now)
http://localhost:5678/setup


# missing libraries mcp-bpmn-server
## pour test1
#source .venv/Scripts/activate
pip install lxml
python -c "from lxml import etree; print(etree.__version__)"

## pour test2
#source .venv/Scripts/activate
npm install bpmn-auto-layout
node -e "require('bpmn-auto-layout'); console.log('OK')"

# reset de la base postgres
docker exec agent_bpmn-db-1 psql -U HMAR -d bpmn_saas -c "DROP TABLE IF EXISTS domain_knowledge;"

# Optional - redimentionner la taille des vecteurs de prostgres pgVector
sed -i 's/vector(1536)/vector(3072)/g' backend-api/db.py
sed -i 's/, dimensions=1536//g' backend-api/db.py
cat backend-api/db.py

# lecture des données d'embeddings dans postgres
docker exec agent_bpmn-db-1 psql -U HMAR -d bpmn_saas -c "SELECT id, title, LEFT(content, 60), vector_dims(embedding) FROM domain_knowledge;"

