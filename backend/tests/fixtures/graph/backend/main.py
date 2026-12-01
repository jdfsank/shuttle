from fastapi import APIRouter
from .service import load_user

router = APIRouter(prefix="/v1")


@router.get("/users")
def users():
    return load_user()
