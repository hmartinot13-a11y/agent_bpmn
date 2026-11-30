import json
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from openai import OpenAI
from mcp import ClientSession
from mcp.client.sse import sse_client

from db import init_db, ingest_document, search_relevant_context

# herve importation du router de jira_sync.py pour l'intégrer à l'application FastAPI
from jira_sync import router as jira_router

MCP_SERVER_URL = os.getenv("MCP_SERVER_URL", "http://mcp-bpmn:8001/sse")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o")

llm_client = OpenAI(
    api_key=os.getenv("OPENAI_API_KEY"),
    base_url=os.getenv("OPENAI_BASE_URL")  # Optionnel : permet de pointer vers Ollama/Mistral
)

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield

app = FastAPI(title="BPMN Architect SaaS API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
# herve connexion avec n8n pour le webhook de synchronisation Jira
app.include_router(jira_router);

  
class GenerateRequest(BaseModel):
    prompt: str
    current_xml: str | None = None  # Permet d'itérer sur un diagramme existant

class KnowledgeRequest(BaseModel):
    title: str
    content: str

SYSTEM_PROMPT = """Tu es un Architecte Solution et Business Analyst expert en modélisation BPMN 2.0.
Ta mission est de transformer la description d'un besoin métier en un diagramme BPMN 2.0 XML complet, clair et strictement valide.

RÈGLES OBLIGATOIRES :
1. Utilise les espaces de noms officiels OMG :
   xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
   xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
   targetNamespace="http://bpmn.io/schema/bpmn"
2. Inclus toujours au moins un <bpmn:startEvent>, des <bpmn:task> (ou userTask/serviceTask), des passerelles (<bpmn:exclusiveGateway>, <bpmn:parallelGateway>) avec des libellés explicites sur les flux sortants, et au moins un <bpmn:endEvent>.
3. NE GÉNÈRE PAS de balises <bpmndi:BPMNDiagram> manuellement : appelle systématiquement l'outil MCP `finalize_bpmn_diagram` avec ton XML logique pour valider le schéma XSD et calculer automatiquement toutes les coordonnées graphiques.
4. Si `finalize_bpmn_diagram` retourne des erreurs XSD ou sémantiques, corrige immédiatement le XML et rappelle `finalize_bpmn_diagram` jusqu'à obtenir `status: "SUCCESS"`.
5. Une fois `status: "SUCCESS"` obtenu, retourne uniquement le XML final validé sans texte superflu autour."""

@app.post("/api/v1/knowledge")
async def add_knowledge(req: KnowledgeRequest):
    """Endpoint permettant d'alimenter la base vectorielle (appelable aussi par n8n)."""
    doc_id = ingest_document(llm_client, req.title, req.content)
    return {"status": "indexed", "id": doc_id}

@app.post("/api/v1/generate-bpmn")
async def generate_bpmn(req: GenerateRequest):
    """Transforme un prompt métier en XML BPMN validé avec layout graphique."""
    rag_context = search_relevant_context(llm_client, req.prompt)

    user_message = f"Contexte et règles métier de référence :\n{rag_context}\n\nBesoin métier à modéliser :\n{req.prompt}"
    if req.current_xml:
        user_message += f"\n\nDiagramme BPMN existant à modifier/enrichir :\n{req.current_xml}"

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message}
    ]

    # Connexion au serveur MCP BPMN via SSE
    async with sse_client(MCP_SERVER_URL) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            # Récupération dynamique des outils exposés par mcp-bpmn-server
            mcp_tools_resp = await session.list_tools()
            openai_tools = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.input_schema,
                    },
                }
                for tool in mcp_tools_resp.tools
            ]

            validated_xml = None

            # Boucle agentique (max 5 itérations d'autocorrection)
            for _ in range(5):
                response = llm_client.chat.completions.create(
                    model=LLM_MODEL,
                    messages=messages,
                    tools=openai_tools,
                    tool_choice="auto",
                    temperature=0.1,
                )
                msg = response.choices[0].message
                messages.append(msg)

                if not msg.tool_calls:
                    break

                for tool_call in msg.tool_calls:
                    fn_name = tool_call.function.name
                    fn_args = json.loads(tool_call.function.arguments)
                    # Herve to understand the tool call
                    # print(f"[MCP CALL] {fn_name} -> {fn_args}")

                    # Exécution de l'outil sur le serveur MCP
                    mcp_result = await session.call_tool(fn_name, fn_args)
                    result_text = mcp_result.content[0].text

                    # Capture directe du XML validé si finalize_bpmn_diagram a réussi
                    try:
                        parsed = json.loads(result_text)
                        if parsed.get("status") == "SUCCESS" and "bpmn_xml" in parsed:
                            validated_xml = parsed["bpmn_xml"]
                    except json.JSONDecodeError:
                        pass

                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": result_text,
                    })

                if validated_xml:
                    return {"status": "success", "bpmn_xml": validated_xml}

    raise HTTPException(
        status_code=422,
        detail="L'agent n'a pas pu produire un diagramme BPMN valide après plusieurs tentatives."
    )