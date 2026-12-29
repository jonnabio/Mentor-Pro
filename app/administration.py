"""Private tutor host plus independent administrator capability."""
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict

from app.llm import limits
from app.writing.tutor import tutor_guard


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int
    policy: limits.Policy


def router(url, api_error, token, hosts):
    private = APIRouter(prefix="/api/admin", dependencies=[Depends(tutor_guard(api_error, token, hosts))])

    def access(response, key, change=None):
        response.headers["Cache-Control"] = "no-store"
        if not key or key == token:
            raise HTTPException(403)
        try:
            return limits.view(url(), key, change.revision if change else None, change.policy if change else None)
        except PermissionError:
            raise HTTPException(403) from None
        except ValueError:
            raise HTTPException(409) from None

    @private.get("/limits")
    def read(response: Response, x_admin_key: str = Header(default="")):
        return access(response, x_admin_key)

    @private.put("/limits")
    def update(response: Response, change: Change, x_admin_key: str = Header(default="")):
        return access(response, x_admin_key, change)

    return private
