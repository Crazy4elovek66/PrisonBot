from fastapi import APIRouter

from web.routers.accounts import public_subrouter as accounts_public_router
from web.routers.assets import public_subrouter as assets_public_router
from web.routers.assets import router as assets_router
from web.routers.bosses import router as bosses_router
from web.routers.combo import router as combo_router
from web.routers.games import router as games_router
from web.routers.notifications import router as notifications_router
from web.routers.prisons import router as prisons_router
from web.routers.profile import router as profile_router
from web.routers.sled import router as sled_router
from web.routers.social import public_subrouter as social_public_router
from web.routers.social import router as social_router
from web.routers.system import public_subrouter as system_public_router
from web.routers.system import router as system_router
from web.routers.wardrobe import router as wardrobe_router


def include_all_routers(api_router: APIRouter, public_router: APIRouter) -> None:
    """Подключает все доменные роутеры к корневым api_router и public_router без дублирования префиксов."""
    public_router.include_router(accounts_public_router)
    public_router.include_router(assets_public_router)
    public_router.include_router(social_public_router)
    public_router.include_router(system_public_router)

    api_router.include_router(assets_router)
    api_router.include_router(system_router)
    api_router.include_router(notifications_router)
    api_router.include_router(profile_router)
    api_router.include_router(bosses_router)
    api_router.include_router(combo_router)
    api_router.include_router(prisons_router)
    api_router.include_router(wardrobe_router)
    api_router.include_router(games_router)
    api_router.include_router(sled_router)
    api_router.include_router(social_router)


def register_routers(api_router: APIRouter, public_router: APIRouter) -> None:
    """Алиас для include_all_routers."""
    include_all_routers(api_router, public_router)
