from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.auth import router as auth_router
from app.api.routes.books import router as books_router
from app.api.routes.news import router as news_router
from app.core.config import settings

app = FastAPI(title="Plataforma de E-books API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        *(origin.strip().rstrip("/") for origin in settings.cors_origins.split(",") if origin.strip()),
    ],
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(auth_router)
app.include_router(books_router)
app.include_router(news_router)


@app.get("/health")
def health():
    return {"status": "ok"}

