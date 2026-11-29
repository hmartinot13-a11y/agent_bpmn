import os
import json
import xml.etree.ElementTree as ET
from typing import List, Optional
from fastapi import APIRouter, HTTPException, Header, Depends
from pydantic import BaseModel
import httpx

router = APIRouter(prefix="/api/v1/integrations/jira", tags=["Jira Sync"])

N8N_WEBHOOK_SECRET = os.getenv("N8N_WEBHOOK_SECRET", "")
N8N_JIRA_SYNC_WEBHOOK_URL = os.getenv("N8N_JIRA_SYNC_WEBHOOK_URL", "")

BPMN_NS = {"bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL"}


# --- Sécurité entre n8n et FastAPI ---
def verify_n8n_secret(x_webhook_secret: str = Header(default="")):
    if N8N_WEBHOOK_SECRET and x_webhook_secret != N8N_WEBHOOK_SECRET:
        raise HTTPException(status_code=401, detail="Invalid webhook secret")


# --- Modèles Pydantic ---
class BpmnToJiraRequest(BaseModel):
    process_name: str
    bpmn_xml: str
    jira_project_key: str = "BPMN"
    push_to_n8n: bool = True


class UserStoryItem(BaseModel):
    task_id: str
    task_type: str
    actor_lane: str
    summary: str
    description_gherkin: str


class BpmnToJiraResponse(BaseModel):
    process_name: str
    jira_project_key: str
    stories_count: int
    stories: List[UserStoryItem]
    n8n_dispatched: bool = False


class JiraWebhookPayload(BaseModel):
    issue_key: str
    summary: str
    description: Optional[str] = ""
    status: str
    jira_project_key: str


# --- Utilitaire d'extraction XML BPMN 2.0 ---
def extract_tasks_with_lanes(bpmn_xml: str) -> List[dict]:
    try:
        root = ET.fromstring(bpmn_xml)
    except ET.ParseError as exc:
        raise HTTPException(status_code=400, detail=f"XML BPMN invalide : {exc}")

    # 1. Associer chaque flowNodeRef au nom de sa Lane
    node_to_lane = {}
    for lane in root.findall(".//bpmn:lane", BPMN_NS):
        lane_name = lane.attrib.get("name") or lane.attrib.get("id", "Acteur non défini")
        for ref in lane.findall("bpmn:flowNodeRef", BPMN_NS):
            if ref.text:
                node_to_lane[ref.text.strip()] = lane_name

    # 2. Extraire les tâches métier (userTask et serviceTask)
    tasks = []
    for tag in ("userTask", "serviceTask", "task"):
        for node in root.findall(f".//bpmn:{tag}", BPMN_NS):
            task_id = node.attrib.get("id", "")
            task_name = node.attrib.get("name", "").strip()
            if not task_name:
                continue
            tasks.append({
                "task_id": task_id,
                "task_type": tag,
                "task_name": task_name,
                "actor_lane": node_to_lane.get(task_id, "Équipe Métier"),
            })
    return tasks


# --- SENS 1 : BPMN -> Gherkin User Stories -> n8n -> Jira ---
@router.post("/extract-stories", response_model=BpmnToJiraResponse)
async def extract_stories_from_bpmn(payload: BpmnToJiraRequest):
    from main import llm_client, LLM_MODEL  # Réutilise votre client Gemini ou Ollama

    raw_tasks = extract_tasks_with_lanes(payload.bpmn_xml)
    if not raw_tasks:
        raise HTTPException(status_code=422, detail="Aucune tâche exploitable trouvée dans le XML BPMN.")

    prompt = (
        f"Processus métier : {payload.process_name}\n"
        f"Voici la liste JSON des tâches extraites du diagramme BPMN :\n"
        f"{json.dumps(raw_tasks, ensure_ascii=False)}\n\n"
        "Pour chaque tâche, génère une User Story agile et ses critères d'acceptation au format Gherkin "
        "(Étant donné / Quand / Alors). Réponds UNIQUEMENT avec un tableau JSON valide au format :\n"
        '[{"task_id": "...", "summary": "...", "description_gherkin": "..."}]'
    )

    completion = llm_client.chat.completions.create(
        model=LLM_MODEL,
        messages=[
            {"role": "system", "content": "Tu es un Technical Product Owner expert BPMN 2.0 et BDD/Gherkin. Réponds uniquement en JSON pur."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
    )

    raw_content = completion.choices[0].message.content.strip()
    # Nettoyage éventuel des balises ```json
    if raw_content.startswith("```"):
        raw_content = raw_content.strip("`").removeprefix("json").strip()

    try:
        generated_list = json.loads(raw_content)
        generated_map = {item["task_id"]: item for item in generated_list}
    except Exception:
        generated_map = {}

    stories: List[UserStoryItem] = []
    for t in raw_tasks:
        gen = generated_map.get(t["task_id"], {})
        stories.append(
            UserStoryItem(
                task_id=t["task_id"],
                task_type=t["task_type"],
                actor_lane=t["actor_lane"],
                summary=gen.get("summary", f"[{t['actor_lane']}] {t['task_name']}"),
                description_gherkin=gen.get(
                    "description_gherkin",
                    f"Étant donné un dossier actif\nQuand {t['actor_lane']} exécute « {t['task_name']} »\nAlors l'étape est validée.",
                ),
            )
        )

    response_data = BpmnToJiraResponse(
        process_name=payload.process_name,
        jira_project_key=payload.jira_project_key,
        stories_count=len(stories),
        stories=stories,
        n8n_dispatched=False,
    )

    # Envoi vers le webhook n8n qui créera les tickets dans Jira
    if payload.push_to_n8n and N8N_JIRA_SYNC_WEBHOOK_URL:
        async with httpx.AsyncClient(timeout=30.0) as client:
            res = await client.post(
                N8N_JIRA_SYNC_WEBHOOK_URL,
                json=response_data.model_dump(),
                headers={"X-Webhook-Secret": N8N_WEBHOOK_SECRET},
            )
            response_data.n8n_dispatched = res.is_success

    return response_data

# --- SENS 2 : Jira -> n8n -> Génération automatique du BPMN ---
import os
from pathlib import Path

@router.post("/from-ticket", dependencies=[Depends(verify_n8n_secret)])
async def generate_bpmn_from_jira_ticket(ticket: JiraWebhookPayload):
    from main import generate_bpmn, GenerateRequest

    requirement_text = (
        f"Ticket Jira : {ticket.issue_key} - {ticket.summary}\n"
        f"Spécification métier :\n{ticket.description or ticket.summary}"
    )

    result = await generate_bpmn(GenerateRequest(prompt=requirement_text))
    bpmn_xml = result["bpmn_xml"]

    # Création du dossier et écriture du fichier Markdown / BPMN
    output_dir = Path("docs/specs")
    output_dir.mkdir(parents=True, exist_ok=True)
    file_path = output_dir / f"{ticket.issue_key}.md"

    markdown_content = (
        f"# Spécification & Diagramme BPMN : {ticket.issue_key}\n\n"
        f"**Résumé :** {ticket.summary}\n\n"
        f"```xml\n{bpmn_xml}\n```\n"
    )
    file_path.write_text(markdown_content, encoding="utf-8")

    return {
        "issue_key": ticket.issue_key,
        "status": "bpmn_generated",
        "file_path": str(file_path),  # -> "docs/specs/SSP-2.md"
        "bpmn_xml": bpmn_xml,
        "rag_sources_used": result.get("sources", []),
    }

# @router.post("/from-ticket", dependencies=[Depends(verify_n8n_secret)])
# async def generate_bpmn_from_jira_ticket(ticket: JiraWebhookPayload):
#    from main import generate_bpmn, GenerateRequest

#    requirement_text = (
#        f"Ticket Jira : {ticket.issue_key} - {ticket.summary}\n"
#        f"Spécification métier :\n{ticket.description or ticket.summary}"
#    )

#    result = await generate_bpmn(GenerateRequest(prompt=requirement_text))

#    return {
#        "issue_key": ticket.issue_key,
#        "status": "bpmn_generated",
#        "bpmn_xml": result["bpmn_xml"],
#        "rag_sources_used": result.get("sources", []),
#    } 

from pathlib import Path
from datetime import datetime
from fastapi import APIRouter, Depends

@router.post("/from-ticket", dependencies=[Depends(verify_n8n_secret)])
async def generate_spec_from_jira_ticket(ticket: JiraWebhookPayload):
    from main import generate_bpmn, GenerateRequest
    # from main import run_bpmn_generation_pipeline

    requirement_text = (
        f"Ticket Jira : {ticket.issue_key} - {ticket.summary}\n"
        f"Spécification initiale :\n{ticket.description or ticket.summary}"
    )
    # Enrichissement via RAG (pgvector) + génération Gherkin/BPMN
    result = await generate_bpmn(GenerateRequest(prompt=requirement_text))
    # result = await run_bpmn_generation_pipeline(user_prompt=requirement_text)
    gherkin_spec = result.get("gherkin") or result.get("bpmn_xml", "")

    # Écriture du fichier Markdown dans le projet (vérifiez que ./docs est monté en volume Docker)
    specs_dir = Path("/app/docs/specs")
    specs_dir.mkdir(parents=True, exist_ok=True)
    md_path = specs_dir / f"{ticket.issue_key}.md"

    md_content = (
        f"# Spécification Technique & Gherkin — {ticket.issue_key}\n\n"
        f"- **Titre :** {ticket.summary}\n"
        f"- **Statut :** En développement\n"
        f"- **Généré le :** {datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"
        f"## Contexte & Description\n{ticket.description or 'N/A'}\n\n"
        f"## Scénarios Gherkin (RAG)\n```gherkin\n{gherkin_spec}\n```\n"
    )
    md_path.write_text(md_content, encoding="utf-8")

    return {
        "issue_key": ticket.issue_key,
        "status": "spec_generated",
        "file_path": f"docs/specs/{ticket.issue_key}.md",
        "markdown_preview": md_content,
    }

