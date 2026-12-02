from dataclasses import dataclass

from ai_service.auth.jwt import AccessTokenVerifier
from ai_service.catalogue.access import AccessChecker
from ai_service.catalogue.client import Catalogue
from ai_service.config import Settings
from ai_service.db.engine import SessionFactory


@dataclass(frozen=True, slots=True)
class AppState:
    """What the api's request handlers share, built once at startup (or by a test)."""

    settings: Settings
    verifier: AccessTokenVerifier
    catalogue: Catalogue
    access: AccessChecker
    sessions: SessionFactory
