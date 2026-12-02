"""Фасад обратной совместимости поверх модульных роутеров `web/routers/*` и `web/deps.py`."""

from fastapi import APIRouter, Depends
from fastapi.routing import APIRoute
from starlette.routing import request_response

from web.auth import verify_admin
from web.deps import (
    ALLOWED_ROUTINE_TARGETS,
    ALLOWED_WEAPONS,
    TenantScopedAPIRoute,
    _SingleFlightCache,
    _finalize_resource_deltas,
    _flight_cache,
    _get_game_http_client,
    _get_hub,
    _hub_source_tag,
    _last_live_biz_data,
    _last_live_player_data,
    _log_action,
    _on_hub_invalidation,
    _ping_probe_lock,
    _schedule_hub_refresh,
    _update_game_resources_hub,
    bot_context,
    get_runtime,
    global_state_hub,
    invalidate_subcaches,
)
from web.routers import include_all_routers
from web.routers.assets import (
    ASSET_CACHE_DIR,
    LOCAL_ICONS_ROOT,
    ROOMS_STATIC_DIR,
    STATIC_ROOM_FILES,
    BatchAssetRequest,
    _ALLOWED_ASSET_PREFIXES,
    _ASSET_CACHE_MANAGER,
    _ASSET_FILENAME_RE,
    _ASSET_LRU_CACHE,
    _ASSET_NEGATIVE_CACHE,
    _ASSET_NEGATIVE_MAX_ITEMS,
    _ASSET_NEGATIVE_TTL_SEC,
    _MAX_LRU_ITEMS,
    _TRANSPARENT_PNG,
    _AssetProxyRateLimiter,
    _fetch_asset_from_cdn,
    _find_local_icon,
    _get_asset_cdn_sem,
    _get_asset_client,
    _load_asset_bytes,
    _lru_get,
    _lru_set,
    _negative_cache_fallback,
    _proxy_asset_url,
    _validate_asset_path_or_400,
    asset_proxy_rate_limiter,
    batch_game_assets,
    close_asset_client,
    get_asset_cache_manager,
    get_asset_cache_stats,
    proxy_game_asset,
    serve_direct_cached_asset,
)
from web.routers.bosses import (
    TIME_MSK_REGEX,
    _enrich_boss_mode_rewards,
    action_activate_boss_buff,
    action_boss_buy_key,
    action_boss_claim,
    action_boss_friend_damage,
    action_boss_hit,
    action_boss_start,
    create_boss_preset,
    delete_boss_preset,
    get_boss_buffs,
    get_boss_presets,
    get_bosses_catalog,
    get_live_boss,
    run_boss_preset,
    stop_boss_preset,
    update_boss_preset,
)
from web.routers.games import (
    get_fartovy_state,
    get_menyala_state,
    get_poker_state,
    get_wheel_state,
    get_zaruby_state,
    post_fartovy_chest_open,
    post_fartovy_spin,
    post_menyala_exchange,
    post_menyala_promo_claim,
    post_poker_box_open,
    post_poker_play,
    post_wheel_case_open,
    post_wheel_spin,
    post_zaruby_claim,
    post_zaruby_start,
)
from web.routers.notifications import (
    delete_notifications,
    get_notifications,
    mark_all_notifications_read,
)
from web.routers.prisons import (
    MasterDrainRequest,
    PrisonDrainRequest,
    action_master_drain,
    action_master_work,
    action_prison_work,
    drain_prison_energy_endpoint,
    get_live_prisons,
)
from web.routers.profile import (
    _build_character_layers,
    action_buy_baul,
    action_claim_monthly,
    action_claim_toilet_paper,
    action_exchange_collection,
    action_kolsik_roll,
    action_play_katala,
    action_routine_collect,
    action_send_podogrev,
    action_upgrade_business,
    action_upgrade_talent,
    get_bauls,
    get_catalogs,
    get_collections,
    get_katala_status,
    get_live_collections,
    get_live_profile,
    get_monthly_state,
    get_talents,
    post_monthly_claim,
    reset_katala_guard,
)
from web.routers.social import (
    _build_outreach_status_payload,
    _get_current_friends_count,
    _handle_friendship_decision,
    _raids_api,
    _sync_friends_stats_to_db,
    _sync_social_request_decision,
    action_accept_friend,
    action_decline_friend,
    action_send_friend_batch,
    action_send_friend_request,
    check_players_obshak_endpoint,
    get_active_players,
    get_friends_stats,
    get_friends_summary,
    get_friendship_requests,
    get_official_news,
    get_official_news_media,
    get_outreach_status,
    get_raids_overview,
    get_safety_status_endpoint,
    get_unified_raids_players,
    parse_raid_post,
    patch_outreach_criteria,
    preview_friends_cleanup,
    run_friends_cleanup,
    run_outreach_now,
    scan_brigades_top_endpoint,
    scan_channels_endpoint,
    scan_guilds_endpoint,
    scan_news_endpoint,
    sync_top_endpoint,
    toggle_friend_whitelist,
)
from web.routers.system import (
    StatusGuardApplyPayload,
    StatusGuardUpdatePayload,
    _parse_client_versions,
    check_server_health_now,
    create_live_stream_ticket,
    get_app_version,
    get_bot_config,
    get_live_delta,
    get_server_health,
    get_system_ping,
    get_workers_status,
    refresh_hub_slice,
    run_actions_now,
    stream_live_state,
    update_config,
)
from web.routers.accounts import get_account_me, post_account_register
from web.routers.wardrobe import (
    _BUNDLE_ROOM_IDS,
    _EFFECT_ROOM_IDS,
    _SPINE_ALT_ROOT_IDS,
    _SPINE_ROOM_IDS,
    SET_TIER_STAT_MAP,
    SET_TIER_STAT_PATTERNS,
    _build_wardrobe_sets,
    _calc_wardrobe_summary,
    _classify_wardrobe_source,
    _extract_item_bonuses,
    _is_blind_kolsik,
    _zone_matches_expected,
    action_wardrobe_buy,
    action_wardrobe_equip,
    get_room_render_info,
    get_wardrobe_overview,
    parse_set_description,
)

def _apply_tenant_route_class(routes) -> None:
    for item in routes:
        if isinstance(item, APIRoute):
            if not isinstance(item, TenantScopedAPIRoute):
                item.__class__ = TenantScopedAPIRoute
                item.app = request_response(item.get_route_handler())
        elif hasattr(item, "original_router") and hasattr(item.original_router, "routes"):
            _apply_tenant_route_class(item.original_router.routes)
        elif hasattr(item, "router") and hasattr(item.router, "routes"):
            _apply_tenant_route_class(item.router.routes)
        elif hasattr(item, "routes"):
            _apply_tenant_route_class(item.routes)


public_router = APIRouter(prefix="/api/v1")
api_router = APIRouter(prefix="/api/v1", dependencies=[Depends(verify_admin)], route_class=TenantScopedAPIRoute)
include_all_routers(api_router, public_router)
_apply_tenant_route_class(api_router.routes)
