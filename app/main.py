
from fastapi import FastAPI
from app.api.find import router as find_router

app = FastAPI(
    title="AgentSearch",
    description="An independent search engine built for AI agents.",
    version="0.1.0",
)

app.include_router(find_router)


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "AgentSearch",
    }
