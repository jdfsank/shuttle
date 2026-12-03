from fastapi import APIRouter

router = APIRouter(prefix="/v1")


@router.get("/users/{user_id}")
def get_user(user_id: int):
    return {"id": user_id}
