"""Website / FAQ URL scraper and safe policy text extractor."""
from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

MAX_HTML_BYTES = 2_000_000
MAX_POLICY_CHARS = 30_000


def _validate_public_url(url: str) -> str:
    parsed = urlparse((url or '').strip())
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('Only valid http:// or https:// URLs are allowed.')
    hostname = parsed.hostname.lower()
    if hostname in ('localhost', '127.0.0.1', '::1', '0.0.0.0') or hostname.endswith('.local'):
        raise ValueError('Local or internal URLs are not allowed.')
    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise ValueError(f'Could not resolve hostname: {hostname}') from exc
    for info in infos:
        ip_str = info[4][0]
        ip = ipaddress.ip_address(ip_str)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise ValueError('URL resolves to a private or restricted IP address.')
    return url.strip()


def extract_text_from_html(html: str, fallback_title: str = 'Policy') -> tuple[str, str]:
    """Strip scripts/nav/footer chrome and return (title, cleaned_text)."""
    soup = BeautifulSoup(html, 'html.parser')
    title = (soup.title.string.strip() if soup.title and soup.title.string else '') or fallback_title
    for tag in soup(['script', 'style', 'noscript', 'svg', 'iframe', 'nav', 'footer', 'header', 'aside']):
        tag.decompose()
    main = soup.find('main') or soup.find('article') or soup.body or soup
    raw = main.get_text(separator='\n')
    lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in raw.splitlines()]
    cleaned = '\n'.join(ln for ln in lines if ln)
    if len(cleaned) > MAX_POLICY_CHARS:
        cleaned = cleaned[:MAX_POLICY_CHARS]
    return title[:160], cleaned


def scrape_policy_url(url: str, timeout: float = 15.0) -> dict[str, str]:
    """Fetch a public webpage and extract clean policy/FAQ text."""
    safe_url = _validate_public_url(url)
    headers = {
        'User-Agent': 'EnterpriseSupportBot/1.0 (+policy-indexer)',
        'Accept': 'text/html,application/xhtml+xml,text/plain;q=0.9',
    }
    with httpx.Client(timeout=timeout, follow_redirects=True, max_redirects=5) as client:
        with client.stream('GET', safe_url, headers=headers) as resp:
            resp.raise_for_status()
            _validate_public_url(str(resp.url))
            chunks = []
            total = 0
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > MAX_HTML_BYTES:
                    break
                chunks.append(chunk)
            content_type = (resp.headers.get('content-type') or '').lower()
            raw_bytes = b''.join(chunks)

    text_body = raw_bytes.decode('utf-8', errors='replace')
    if 'text/plain' in content_type or 'text/markdown' in content_type:
        title = urlparse(safe_url).path.rsplit('/', 1)[-1] or urlparse(safe_url).hostname or 'Policy'
        cleaned = text_body.strip()[:MAX_POLICY_CHARS]
    else:
        title, cleaned = extract_text_from_html(text_body, fallback_title=urlparse(safe_url).hostname or 'Policy')

    if len(cleaned) < 20:
        raise ValueError('Could not extract meaningful text from the provided URL.')

    doc_id = 'url_' + hashlib.sha1(safe_url.encode('utf-8')).hexdigest()[:12]
    return {'id': doc_id, 'title': title, 'body': cleaned, 'source_url': safe_url}


def slugify_doc_id(title: str) -> str:
    slug = re.sub(r'[^a-z0-9]+', '_', (title or '').lower()).strip('_')
    if not slug:
        slug = 'policy_' + hashlib.sha1((title or 'doc').encode('utf-8')).hexdigest()[:8]
    return slug[:64]


def chunk_text(text: str, chunk_size: int = 1200, overlap: int = 150) -> list[str]:
    """Split long policy/FAQ pages into overlapping chunks for accurate Pinecone retrieval."""
    body = (text or '').strip()
    if not body:
        return []
    if len(body) <= chunk_size:
        return [body]
    chunks: list[str] = []
    start = 0
    while start < len(body):
        end = min(len(body), start + chunk_size)
        if end < len(body):
            # Prefer breaking on a newline or sentence boundary
            boundary = max(body.rfind('\n', start, end), body.rfind('. ', start, end))
            if boundary > start + chunk_size // 2:
                end = boundary + 1
        chunk = body[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(body):
            break
        start = max(end - overlap, start + 1)
    return chunks
