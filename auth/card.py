"""The signed-in creator's own V Score card (claimed through Google sign-in)."""
from fastapi import APIRouter, Depends

from auth.deps import require_role
from core import pg

router = APIRouter(prefix="/api/v1/creator", tags=["creator"])


@router.get("/estimate")
def estimate(ctx=Depends(require_role("creator"))):
    with pg.conn() as c:
        row = c.execute("SELECT legacy_creator_id FROM claimed_cards WHERE user_id=%s", (ctx["user"]["id"],)).fetchone()
    if not row:
        return {"card": None}
    import db
    return {"card": db.get_creator_card(row["legacy_creator_id"])}
