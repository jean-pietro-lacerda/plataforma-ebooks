import json
import re
from asyncio import timeout
from urllib.parse import urlencode
from xml.etree import ElementTree

import httpx
from fastapi import HTTPException

ARCHIVE_SEARCH = "https://archive.org/advancedsearch.php"
GUTENBERG_MIRROR = "https://gutenberg.pglaf.org/cache/epub"
PAGE_SIZE = 32
CATALOG_QUERY = (
    'collection:gutenberg AND mediatype:texts AND rights:"Public domain in the USA." '
    'AND NOT access-restricted-item:true AND source:[* TO *]'
)
GUTENBERG_SOURCE = re.compile(r"https?://(?:www\.)?gutenberg\.org/ebooks/([1-9]\d*)/?")
NS = {
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "dc": "http://purl.org/dc/terms/",
    "pg": "http://www.gutenberg.org/2009/pgterms/",
}


async def _request(url: str, params: dict | None = None) -> httpx.Response:
    try:
        async with timeout(8):
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    url, params=params, headers={"User-Agent": "ebooks/1.0 (+https://nebooks.vercel.app)"}
                )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(404, "Livro não encontrado no catálogo externo.") from None
        raise HTTPException(503, "A fonte alternativa do Project Gutenberg está indisponível.") from None
    except (TimeoutError, httpx.RequestError):
        raise HTTPException(503, "A fonte alternativa do Project Gutenberg não respondeu.") from None
    return response


def _term(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


async def fetch_archive_catalog(params: dict | None) -> dict:
    params = params or {}
    page = int(params.get("page", 1))
    sort = params.get("sort", "popular")
    if sort not in ("popular", "ascending", "descending"):
        raise HTTPException(400, "Ordenação inválida para o catálogo de livros.")
    if any(params.get(name) for name in ("author_year_start", "author_year_end", "mime_type")):
        raise HTTPException(503, "A fonte alternativa não oferece todos os filtros solicitados.")

    copyrights = None
    if "copyright" in params:
        copyrights = {value.strip().lower() for value in params["copyright"].split(",")}
        if not copyrights <= {"false", "true", "null"}:
            raise HTTPException(400, "Filtro de direitos autorais inválido.")

    terms = [CATALOG_QUERY]
    for word in params.get("search", "").split():
        term = _term(word)
        terms.append(f"(title:{term} OR creator:{term})")
    if topic := params.get("topic", "").strip():
        terms.append(f"subject:{_term(topic)}")
    languages = [code.strip() for code in params.get("languages", "").split(",") if code.strip()]
    if languages:
        terms.append("(" + " OR ".join(f"language:{_term(code)}" for code in languages) + ")")
    ids = None
    if "ids" in params:
        values = [value.strip() for value in params["ids"].split(",")]
        if any(not re.fullmatch(r"[0-9]+", value) or not value.lstrip("0") for value in values):
            raise HTTPException(400, "Parâmetros inválidos para a consulta ao catálogo externo.")
        ids = {value.lstrip("0") for value in values}
        sources = [
            f"source:{_term(f'{scheme}://www.gutenberg.org/ebooks/{book_id}')}"
            for book_id in ids for scheme in ("http", "https")
        ]
        terms.append("(" + " OR ".join(sources) + ")")

    if copyrights is not None and "false" not in copyrights:
        if page > 1:
            raise HTTPException(404, "Página não encontrada no catálogo externo.")
        return {"count": 0, "next": None, "previous": None, "results": []}

    numeric_sort = sort != "popular"
    response = await _request(ARCHIVE_SEARCH, {
        "q": " AND ".join(terms),
        "fl[]": ["source", "title", "creator"],
        "rows": PAGE_SIZE,
        "page": 1 if numeric_sort else page,
        "sort[]": ["downloads desc", "identifier asc"],
        "output": "json",
    })
    try:
        payload = response.json()["response"]
        count = payload["numFound"]
        if type(count) is not int or count < 0:
            raise ValueError("Contagem inválida")
        if numeric_sort and count > PAGE_SIZE:
            raise HTTPException(503, "A fonte alternativa não consegue ordenar esta consulta por ID. Refine a busca ou use a ordenação por popularidade.")

        results = []
        seen = set()
        for item in payload["docs"]:
            source = item.get("source")
            match = GUTENBERG_SOURCE.fullmatch(source) if isinstance(source, str) else None
            if not match or (ids is not None and match[1] not in ids):
                continue
            book_id = int(match[1])
            if book_id in seen:
                continue
            seen.add(book_id)
            creators = item.get("creator") or []
            if isinstance(creators, str):
                creators = [creators]
            results.append({
                "id": book_id,
                "title": item["title"] if isinstance(item.get("title"), str) else None,
                "authors": [{"name": name} for name in creators if isinstance(name, str)],
                "formats": {"image/jpeg": f"{GUTENBERG_MIRROR}/{book_id}/pg{book_id}.cover.medium.jpg"},
            })
        if numeric_sort:
            results.sort(key=lambda book: book["id"], reverse=sort == "descending")
            count = len(results)
        elif page == 1 and count <= PAGE_SIZE:
            count = len(results)
        if page > 1 and (page - 1) * PAGE_SIZE >= count:
            raise HTTPException(404, "Página não encontrada no catálogo externo.")
        return {
            "count": count,
            "next": f"/books?{urlencode({**params, 'page': page + 1})}" if page * PAGE_SIZE < count else None,
            "previous": f"/books?{urlencode({**params, 'page': page - 1})}" if page > 1 else None,
            "results": results,
        }
    except (KeyError, TypeError, AttributeError, ValueError):
        raise HTTPException(503, "A fonte alternativa retornou um catálogo inválido.") from None


async def fetch_mirror_book(book_id: int) -> dict:
    base = f"{GUTENBERG_MIRROR}/{book_id}/pg{book_id}"
    response = await _request(f"{base}.rdf")
    try:
        ebook = ElementTree.fromstring(response.content).find("pg:ebook", NS)
    except ElementTree.ParseError:
        raise HTTPException(503, "O espelho retornou metadados inválidos.") from None
    if ebook is None:
        raise HTTPException(503, "O espelho retornou metadados inválidos.")
    if ebook.findtext("dc:rights", namespaces=NS) != "Public domain in the USA.":
        raise HTTPException(404, "Livro não disponível no catálogo de acesso público.")

    types = {
        (value.text or "").split(";", 1)[0]
        for value in ebook.findall("dc:hasFormat/pg:file/dc:format/rdf:Description/rdf:value", NS)
    }
    formats = {}
    if "image/jpeg" in types:
        formats["image/jpeg"] = f"{base}.cover.medium.jpg"
    if "application/epub+zip" in types:
        formats["application/epub+zip"] = f"{base}.epub"
    if "text/html" in types:
        formats["text/html"] = f"{base}-images.html"
    if "text/plain" in types:
        formats["text/plain"] = f"{base}.txt"

    return {
        "id": book_id,
        "title": ebook.findtext("dc:title", namespaces=NS),
        "authors": [
            {"name": name.text} for name in ebook.findall("dc:creator/pg:agent/pg:name", NS)
        ],
        "summaries": [summary.text for summary in ebook.findall("pg:marc520", NS)],
        "formats": formats,
    }
