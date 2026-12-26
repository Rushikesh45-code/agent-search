
from fastapi import APIRouter
from app.schemas.find import FindRequest, FindResponse

router = APIRouter()


@router.post("/find", response_model=FindResponse)
def find(request: FindRequest):
    # Temporary response until we connect the search index.
    return FindResponse(
        query=request.query,
        results=[],
        total=0,
    )
