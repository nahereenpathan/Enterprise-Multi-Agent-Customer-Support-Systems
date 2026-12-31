"""Pinecone policy retrieval and thread-isolated semantic memory. No offline fallback."""
import hashlib
import math
import time
from functools import lru_cache

from app.config import settings
from app.services.knowledge import chunk_text

DIM = int(settings.gemini_embed_dim or 1024)


@lru_cache(maxsize=1)
def client():
    from pinecone import Pinecone
    if not settings.pinecone_api_key:
        raise RuntimeError('PINECONE_API_KEY is required')
    return Pinecone(api_key=settings.pinecone_api_key)


def ensure_index():
    from pinecone import ServerlessSpec
    pc = client()
    if settings.pinecone_index not in pc.list_indexes().names():
        pc.create_index(
            name=settings.pinecone_index, dimension=DIM, metric='cosine',
            spec=ServerlessSpec(cloud=settings.pinecone_cloud, region=settings.pinecone_region),
        )
    for _ in range(60):
        info = pc.describe_index(settings.pinecone_index)
        if info.dimension != DIM:
            raise RuntimeError(f'Pinecone index has dimension {info.dimension}; expected {DIM}')
        if info.status.get('ready'):
            return pc.Index(settings.pinecone_index)
        time.sleep(2)
    raise RuntimeError('Pinecone index not ready within 120 seconds')


@lru_cache(maxsize=1)
def index():
    return ensure_index()


def embedding(text):
    """Gemini embedding, cut to DIM and normalized (Pinecone cosine)."""
    from google import genai
    from google.genai import types
    gc = genai.Client(api_key=settings.google_api_key)
    r = gc.models.embed_content(
        model=settings.gemini_embed_model,
        contents=text,
        config=types.EmbedContentConfig(output_dimensionality=DIM),
    )
    vector = list(r.embeddings[0].values)
    if len(vector) != DIM:
        raise RuntimeError('Embedding dimension mismatch')
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]


def upsert_policy_vectors(doc):
    """Chunk a single policy document and upsert its vectors into Pinecone."""
    idx = index()
    doc_id = str(doc['id'])
    title = doc['title']
    chunks = chunk_text(doc['body'])
    delete_policy_vectors(doc_id)
    vectors = []
    for i, chunk in enumerate(chunks):
        content = f"{title}\n{chunk}"
        vid = doc_id if len(chunks) == 1 else f"{doc_id}::chunk::{i}"
        vectors.append({
            'id': vid,
            'values': embedding(content),
            'metadata': {
                'doc_id': doc_id,
                'title': title,
                'text': content,
                'source_url': doc.get('source_url') or '',
                'chunk_index': i,
            },
        })
    if vectors:
        idx.upsert(vectors=vectors, namespace='company-policy')
    return {'doc_id': doc_id, 'chunks': len(vectors), 'namespace': 'company-policy'}


def delete_policy_vectors(doc_id):
    """Remove all Pinecone vectors belonging to a policy document ID."""
    idx = index()
    doc_id = str(doc_id)
    try:
        idx.delete(filter={'doc_id': {'$eq': doc_id}}, namespace='company-policy')
    except Exception:
        # Fallback for legacy single-vector IDs uploaded without doc_id metadata
        try:
            idx.delete(ids=[doc_id], namespace='company-policy')
        except Exception:
            pass
    try:
        idx.delete(ids=[doc_id], namespace='company-policy')
    except Exception:
        pass


def seed_policies(docs):
    total_chunks = 0
    for doc in docs:
        res = upsert_policy_vectors(doc)
        total_chunks += res['chunks']
    return {'indexed': len(docs), 'chunks': total_chunks, 'namespace': 'company-policy'}


def search_policies(question, top_k=5):
    result = index().query(
        vector=embedding(question), top_k=top_k, include_metadata=True,
        namespace='company-policy',
    )
    return [m.metadata['text'] for m in result.matches if m.metadata and m.metadata.get('text')]


def upsert_fact(thread_id, key, value):
    """Stable vector ID overwrites old preference when updated; scoped by thread."""
    text = f'{key}: {value}'
    vector_id = hashlib.sha256(f'{thread_id}:{key}'.encode()).hexdigest()
    index().upsert(
        vectors=[{
            'id': vector_id,
            'values': embedding(text),
            'metadata': {'text': text, 'thread_id': thread_id, 'key': key},
        }],
        namespace='customer-memory',
    )


def search_memories(thread_id, question, top_k=5):
    result = index().query(
        vector=embedding(question), top_k=top_k, include_metadata=True,
        namespace='customer-memory', filter={'thread_id': {'$eq': thread_id}},
    )
    return [m.metadata['text'] for m in result.matches if m.metadata and m.metadata.get('text')]