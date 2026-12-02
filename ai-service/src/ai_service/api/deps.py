from typing import Annotated

from fastapi import Depends, Path, Request

from ai_service.catalogue.schemas import ID_PATTERN
from ai_service.state import AppState


async def app_state(request: Request) -> AppState:
    state = getattr(request.app.state, "ai", None)
    if not isinstance(state, AppState):
        raise RuntimeError("the application state is not initialised")
    return state


State = Annotated[AppState, Depends(app_state)]
VideoId = Annotated[str, Path(pattern=ID_PATTERN)]
CourseId = Annotated[str, Path(pattern=ID_PATTERN)]
