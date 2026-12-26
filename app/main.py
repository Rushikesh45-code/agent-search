from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from app.api.find import error
from app.api.find import router as find_router
from app.database import initialize_database


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    yield


app = FastAPI(
    title="AgentSearch",
    description="An independent search engine built for AI agents.",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(find_router)


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exception):
    return error(422, "invalid_request", str(exception.errors()[:3]))


@app.exception_handler(Exception)
async def internal_error(request, exception):
    return error(500, "internal_error", type(exception).__name__)


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "AgentSearch",
    }
