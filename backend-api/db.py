import os
import psycopg
from pgvector.psycopg import register_vector
from openai import OpenAI

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@db:5432/bpmn_saas")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")

def get_embedding(client: OpenAI, text: str) -> list[float]:
    resp = client.embeddings.create(input=[text], model=EMBEDDING_MODEL)
    return resp.data[0].embedding

def init_db() -> None:
    """Initialise l'extension pgvector et la table des règles métier / exemples BPMN."""
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        register_vector(conn)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS domain_knowledge (
                id SERIAL PRIMARY KEY,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                embedding vector(3072)
            );
        """)

def ingest_document(client: OpenAI, title: str, content: str) -> int:
    """Ajoute une règle métier ou un exemple de processus dans pgvector."""
    emb = get_embedding(client, f"{title}\n{content}")
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        register_vector(conn)
        cur = conn.execute(
            "INSERT INTO domain_knowledge (title, content, embedding) VALUES (%s, %s, %s) RETURNING id;",
            (title, content, emb)
        )
        return cur.fetchone()[0]

def search_relevant_context(client: OpenAI, query: str, limit: int = 3) -> str:
    """Récupère les règles métier les plus proches sémantiquement du besoin saisi."""
    try:
        query_emb = get_embedding(client, query)
        with psycopg.connect(DATABASE_URL) as conn:
            register_vector(conn)
            rows = conn.execute(
                """
                SELECT title, content
                FROM domain_knowledge
                ORDER BY embedding <=> %s::vector
                LIMIT %s;
                """,
                (query_emb, limit)
            ).fetchall()
        if not rows:
            return "Aucun référentiel spécifique enregistré."
        return "\n\n".join([f"### {r[0]}\n{r[1]}" for r in rows])
    except Exception:
        return "Contexte vectoriel indisponible."