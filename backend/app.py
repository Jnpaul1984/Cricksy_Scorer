from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncGenerator
from contextlib import suppress
from pathlib import Path
from typing import Any

import socketio  # type: ignore[import-not-found]
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.config.settings import settings as default_settings
from backend.config.settings import _DEFAULT_CORS

from backend.error_handlers import install_exception_handlers  # NEW
from backend.middleware.request_logging import RequestLoggingMiddleware

# Observability and error handling (install on FastAPI app, not ASGI wrapper)
from backend.middleware.observability import (  # NEW
    AccessLogMiddleware,
    CorrelationIdMiddleware,
)
from backend.routes.admin import router as admin_router
from backend.routes.admin_incidents import router as admin_incidents_router
from backend.routes.operational_incident_delivery import router as incident_delivery_router
from backend.routes.ai import router as ai_router
from backend.routes.ai_insight_review import router as ai_insight_review_router
from backend.routes.ai_usage import router as ai_usage_router
from backend.routes.analytics import router as analytics_router
from backend.routes.player_analytics import router as player_analytics_router
from backend.routes.player_development import router as player_development_router
from backend.routes.player_improvement import router as player_improvement_router
from backend.routes.pressure_analysis import router as pressure_analysis_router
from backend.routes.phase_analysis import router as phase_analysis_router
from backend.routes.analyst_pro import router as analyst_pro_router
from backend.routes.analytics_case_study import router as analytics_case_study_router
from backend.routes.tactical_suggestions import router as tactical_suggestions_router
from backend.routes.training_drills import router as training_drills_router
from backend.routes.dismissal_patterns import router as dismissal_patterns_router
from backend.routes.pitch_heatmaps import router as pitch_heatmaps_router
from backend.routes.ball_clustering import router as ball_clustering_router
from backend.routes.sponsor_rotation import router as sponsor_rotation_router
from backend.routes.branding import router as branding_router
from backend.routes.auth_router import router as auth_router
from backend.routes.service_auth import router as service_auth_router
from backend.routes.completion_recovery_service import router as completion_recovery_service_router
from backend.routes.beta_access import router as beta_access_router
from backend.routes.billing import router as billing_router
from backend.routes.coach_notes import router as coach_notes_router
from backend.routes.moment_markers import router as moment_markers_router
from backend.routes.organization_announcements import router as organization_announcements_router
from backend.routes.organization_attendance import router as organization_attendance_router
from backend.routes.organization_availability import router as organization_availability_router
from backend.routes.organization_events import router as organization_events_router
from backend.routes.organization_notifications import router as organization_notifications_router
from backend.routes.organization_selection_plans import (
    router as organization_selection_plans_router,
)
from backend.routes.organizations import router as organizations_router
from backend.routes.organization_publication import router as organization_publication_router
from backend.routes.organization_sponsor_placements import (
    router as organization_sponsor_placements_router,
)
from backend.routes.public_favorites import router as public_favorites_router
from backend.routes.school_competitions import router as school_competitions_router
from backend.routes.school_statistics import router as school_statistics_router
from backend.routes.school_matches import router as school_matches_router
from backend.routes.pricing import router as pricing_router

# Routers
from backend.routes.coach_pro import router as coach_pro_router
from backend.routes.coach_pro_plus import router as coach_pro_plus_router
from backend.routes.dls import router as dls_router
from backend.routes.fan_mode import router as fan_mode_router
from backend.routes.feedback import router as feedback_router
from backend.routes.teams import router as teams_router
from backend.routes.game_admin import router as game_admin_router
from backend.routes.gameplay import get_db as gameplay_get_db
from backend.routes.gameplay import (
    router as gameplay_router,  # type: ignore[attr-defined]
)
from backend.routes.games_core import router as games_core_router  # NEW
from backend.routes.games_dls import router as games_dls_router
from backend.routes.games_router import router as games_router
from backend.routes.health import router as health_router
from backend.routes.historical_import import router as historical_import_router
from backend.routes.historical_stats import router as historical_stats_router
from backend.routes.tournament_intelligence import router as tournament_intelligence_router
from backend.routes.podcast_prep import router as podcast_prep_router
from backend.routes.cpl_roster import router as cpl_roster_router
from backend.routes.interruptions import router as interruptions_router
from backend.routes.matches import router as matches_router
from backend.routes.mental_questionnaires import router as mental_questionnaires_router
from backend.routes.players import router as players_router
from backend.routes.prediction import router as prediction_router
from backend.routes.sponsors import router as sponsors_router
from backend.routes.testing import router as testing_router
from backend.routes.tournaments import router as tournaments_router
from backend.routes.users_router import router as users_router
from backend.services.live_bus import set_socketio_server as _set_bus_sio
from backend.routes import admin_agents

# Socket handlers and live bus
from backend.socket_handlers import register_sio
from backend.sql_app import database as db
from backend.sql_app.database import get_db as db_get_db  # type: ignore[unused-ignore]

# DB dependency and in-memory wiring
# sqlalchemy AsyncSession is provided by database.get_db dependency when needed


__all__ = ["create_app"]

# Optional in-memory CRUD support
InMemoryCrudRepoClass: Any | None = None
enable_in_memory_crud_fn: Any | None = None
_memory_repo: Any | None = None
try:
    from backend.testsupport.in_memory_crud import InMemoryCrudRepository as _IMRepo
    from backend.testsupport.in_memory_crud import enable_in_memory_crud as _enable_fn

    InMemoryCrudRepoClass = _IMRepo
    enable_in_memory_crud_fn = _enable_fn
except Exception:
    InMemoryCrudRepoClass = None
    enable_in_memory_crud_fn = None  # nosec


# Minimal no-op async session & result for in-memory mode safety
class _FakeResult:
    def __init__(self, query: Any = None):
        self._query = query

    def scalars(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        # synchronous .all() to match SQLAlchemy's Result.scalars().all()
        return []

    def first(self) -> Any | None:
        return None

    def scalar_one_or_none(self) -> Any | None:
        # Check if this is a VideoSession query
        if self._query is not None and hasattr(self._query, "whereclause"):
            query_str = str(self._query)
            # VideoSession query
            if "video_sessions" in query_str.lower():
                whereclause = str(self._query.whereclause)
                for session_id, session in _in_memory_video_sessions.items():
                    if session_id in whereclause or str(session.id) in whereclause:
                        return session
            # VideoMomentMarker query
            elif "video_moment_markers" in query_str.lower():
                whereclause = str(self._query.whereclause)
                for marker_id, marker in _in_memory_moment_markers.items():
                    if marker_id in whereclause or str(marker.id) in whereclause:
                        return marker
            # User query (for authentication)
            elif "users" in query_str.lower():
                whereclause = str(self._query.whereclause)
                from backend import security

                for user in security._in_memory_users.values():
                    if str(user.id) in whereclause or user.email in whereclause:
                        return user
        return None


class _MemoryExecResult(_FakeResult):
    """Result wrapper used by the in-memory session to return async .all() values.

    The wrapper implements async all() and keeps scalars() returning itself so
    callers can do `await res.scalars().all()` or `await res.all()`.
    """

    def __init__(self, fetcher: Any):
        # fetcher should be a callable that returns an awaitable returning a list
        super().__init__(query=None)
        self._fetcher = fetcher

    def scalar_one_or_none(self) -> Any | None:
        """Return the first item from the fetcher, or None if empty."""
        try:
            items = self._fetcher()
            if hasattr(items, "__iter__"):
                for item in items:
                    return item
        except Exception:
            pass
        return None

    def all(self) -> Any:
        """Return an object that is both awaitable and iterable/list-like.

        - Awaiting it runs the underlying async fetcher and returns the list.
        - Iterating over it (or accessing like a list) will attempt to fetch the
          data synchronously when possible; if the fetcher is async and the
          event loop is running, iteration will fall back to an empty list to
          avoid runtime errors.
        """

        fetcher = self._fetcher

        class _MaybeAwaitableList:
            def __init__(self, fetcher: Any):
                self._fetcher = fetcher
                self._value: list[Any] | None = None

            def _ensure_sync(self) -> list[Any]:
                if self._value is not None:
                    return self._value
                try:
                    val = self._fetcher()
                except TypeError:
                    val = self._fetcher  # nosec

                if hasattr(val, "__await__"):
                    # If the loop is not running we can run the coroutine.
                    try:
                        loop = asyncio.get_event_loop()
                    except RuntimeError:
                        loop = None  # nosec

                    if loop is None or not loop.is_running():
                        # Safe to run synchronously
                        try:
                            self._value = asyncio.get_event_loop().run_until_complete(val)
                        except Exception:
                            self._value = []  # nosec
                    else:
                        # We're inside an event loop; can't run coroutine synchronously
                        self._value = []
                else:
                    self._value = val

                return self._value if self._value is not None else []

            # Make it awaitable
            def __await__(self):
                try:
                    val = self._fetcher()
                except TypeError:
                    val = self._fetcher  # nosec

                if hasattr(val, "__await__"):
                    return val.__await__()

                async def _wrap():
                    return val

                return _wrap().__await__()

            # list-like methods
            def __iter__(self):
                return iter(self._ensure_sync())

            def __len__(self):
                return len(self._ensure_sync())

            def __getitem__(self, idx: int):
                return self._ensure_sync()[idx]

            def __repr__(self) -> str:  # pragma: no cover - convenience
                return repr(self._ensure_sync())

        return _MaybeAwaitableList(fetcher)


class _FakeSession:
    def add(self, obj: Any) -> None:
        # Store coaching models in in-memory dictionaries
        try:
            from backend.sql_app.models import VideoSession, VideoMomentMarker, CoachNote, Player

            if isinstance(obj, VideoSession):
                _in_memory_video_sessions[obj.id] = obj
            elif isinstance(obj, VideoMomentMarker):
                _in_memory_moment_markers[obj.id] = obj
            elif isinstance(obj, CoachNote):
                _in_memory_coach_notes[obj.id] = obj
            elif isinstance(obj, Player):
                _in_memory_players[obj.id] = obj
        except ImportError:
            pass

    def add_all(self, seq: list[Any]) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def delete(self, obj: Any) -> None:
        """Delete object from in-memory storage."""
        try:
            from backend.sql_app.models import VideoSession, VideoMomentMarker, CoachNote

            if isinstance(obj, VideoMomentMarker):
                _in_memory_moment_markers.pop(obj.id, None)
            elif isinstance(obj, VideoSession):
                _in_memory_video_sessions.pop(obj.id, None)
            elif isinstance(obj, CoachNote):
                _in_memory_coach_notes.pop(obj.id, None)
        except ImportError:
            pass

    async def refresh(self, obj: Any) -> None:
        pass

    async def rollback(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def execute(self, *args: Any, **kwargs: Any) -> _FakeResult:
        # Patch: If the query is for games with results, return those from in-memory CRUD
        # use the repo class configured at module import time (tests support)
        repo_class = InMemoryCrudRepoClass
        # Detect query for games with result
        if args and hasattr(args[0], "whereclause") and "result" in str(args[0].whereclause):
            repo = globals().get("_memory_repo")
            if repo is None and repo_class is not None:
                repo = repo_class()
                globals()["_memory_repo"] = repo
            if repo is not None:
                # return an execution result whose .scalars().all() is awaitable
                return _MemoryExecResult(lambda: repo.list_games_with_result())
        if args and "from games" in str(args[0]).lower():
            repo = globals().get("_memory_repo")
            if repo is None and repo_class is not None:
                repo = repo_class()
                globals()["_memory_repo"] = repo
            if repo is not None:
                # return all stored games (sync list wrapped in async fetcher)
                return _MemoryExecResult(lambda: list(repo._games.values()))
        # Handle VideoMomentMarker list queries
        if args and hasattr(args[0], "whereclause"):
            query_str = str(args[0])
            if "video_moment_markers" in query_str.lower():
                # Filter markers by session_id if in whereclause
                whereclause = str(args[0].whereclause)
                markers = []
                for marker in _in_memory_moment_markers.values():
                    # Check if this marker matches the query (simple string match)
                    if (
                        not whereclause
                        or str(marker.video_session_id) in whereclause
                        or "video_session_id" not in whereclause
                    ):
                        markers.append(marker)
                # Sort by timestamp_ms ascending (contract requirement)
                markers.sort(key=lambda m: m.timestamp_ms)
                return _MemoryExecResult(lambda: markers)
        # Return result with query for scalar_one_or_none() support
        query = args[0] if args else None
        return _FakeResult(query=query)

    # ADD THIS: emulate AsyncSession.scalar(...) for in-memory mode
    async def scalar(self, *args: Any, **kwargs: Any) -> Any | None:
        # Check if this is a VideoSession query
        if args and hasattr(args[0], "whereclause"):
            query_str = str(args[0])
            # VideoSession query
            if "video_sessions" in query_str.lower():
                # Extract session_id from whereclause
                whereclause = str(args[0].whereclause)
                for session_id, session in _in_memory_video_sessions.items():
                    if session_id in whereclause or str(session.id) in whereclause:
                        return session
            # VideoMomentMarker query
            elif "video_moment_markers" in query_str.lower():
                whereclause = str(args[0].whereclause)
                for marker_id, marker in _in_memory_moment_markers.items():
                    if marker_id in whereclause or str(marker.id) in whereclause:
                        return marker
        # We don't have a real DB in in-memory mode; returning None lets routes 404 cleanly
        return None

    async def get(self, entity: Any, ident: Any, **kwargs: Any) -> Any | None:
        # Try to find in in-memory users if entity is User
        try:
            from backend import security
            from backend.sql_app import models

            if entity == models.User:
                # security._in_memory_users is keyed by email.
                # We have ident (id).
                for user in security._in_memory_users.values():
                    if str(user.id) == str(ident):
                        return user

            # Support VideoSession lookup
            if entity == models.VideoSession:
                return _in_memory_video_sessions.get(str(ident))

            # Support VideoMomentMarker lookup
            if entity == models.VideoMomentMarker:
                return _in_memory_moment_markers.get(str(ident))

            # Support CoachNote lookup
            if entity == models.CoachNote:
                return _in_memory_coach_notes.get(str(ident))

            # Support Player lookup
            if entity == models.Player:
                return _in_memory_players.get(int(ident))

        except ImportError:
            pass
        return None


# In-memory storage for coaching models (used in tests)
_in_memory_video_sessions: dict[str, Any] = {}
_in_memory_moment_markers: dict[str, Any] = {}
_in_memory_coach_notes: dict[str, Any] = {}
_in_memory_players: dict[int, Any] = {}


def create_app(
    settings_override: Any | None = None,
) -> tuple[socketio.ASGIApp, FastAPI]:
    settings = settings_override or default_settings

    logging.basicConfig(
        level=getattr(logging, str(settings.LOG_LEVEL).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    _sio = socketio.AsyncServer(
        async_mode="asgi", cors_allowed_origins=settings.SIO_CORS_ALLOWED_ORIGINS
    )  # type: ignore[call-arg]
    sio = _sio
    fastapi_app = FastAPI(title=settings.API_TITLE)
    fastapi_app.state.sio = sio

    # Install middlewares and exception handlers on FastAPI app (not ASGI wrapper)
    fastapi_app.add_middleware(RequestLoggingMiddleware)
    fastapi_app.add_middleware(CorrelationIdMiddleware)  # ensures request_id for error payloads
    fastapi_app.add_middleware(AccessLogMiddleware)
    install_exception_handlers(fastapi_app)

    STATIC_ROOT: Path = settings.STATIC_ROOT
    fastapi_app.mount("/static", StaticFiles(directory=STATIC_ROOT), name="static")

    raw_cors_origins = str(getattr(settings, "BACKEND_CORS_ORIGINS", "")).strip()
    cors_origins = [origin.strip() for origin in raw_cors_origins.split(",") if origin.strip()]
    if not cors_origins:
        cors_origins = _DEFAULT_CORS

    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )

    register_sio(sio)
    _set_bus_sio(sio)

    # Include routers
    fastapi_app.include_router(auth_router)
    fastapi_app.include_router(service_auth_router)
    fastapi_app.include_router(completion_recovery_service_router)
    fastapi_app.include_router(games_dls_router)
    fastapi_app.include_router(interruptions_router)
    fastapi_app.include_router(games_router)
    fastapi_app.include_router(gameplay_router)
    fastapi_app.include_router(dls_router)
    fastapi_app.include_router(game_admin_router)
    fastapi_app.include_router(health_router)
    fastapi_app.include_router(historical_import_router)
    fastapi_app.include_router(historical_stats_router)
    fastapi_app.include_router(tournament_intelligence_router)
    fastapi_app.include_router(podcast_prep_router)
    fastapi_app.include_router(cpl_roster_router)
    fastapi_app.include_router(sponsors_router)
    fastapi_app.include_router(games_core_router)
    fastapi_app.include_router(prediction_router)
    fastapi_app.include_router(analytics_router)
    fastapi_app.include_router(player_analytics_router)
    fastapi_app.include_router(player_development_router)
    fastapi_app.include_router(player_improvement_router)
    fastapi_app.include_router(pressure_analysis_router)
    fastapi_app.include_router(phase_analysis_router)
    fastapi_app.include_router(tactical_suggestions_router)
    fastapi_app.include_router(training_drills_router)
    fastapi_app.include_router(dismissal_patterns_router)
    fastapi_app.include_router(pitch_heatmaps_router)
    fastapi_app.include_router(ball_clustering_router)
    fastapi_app.include_router(sponsor_rotation_router)
    fastapi_app.include_router(branding_router)
    fastapi_app.include_router(players_router)
    fastapi_app.include_router(mental_questionnaires_router)
    fastapi_app.include_router(fan_mode_router)
    fastapi_app.include_router(analyst_pro_router)
    fastapi_app.include_router(analytics_case_study_router)
    fastapi_app.include_router(coach_pro_router)
    fastapi_app.include_router(coach_pro_plus_router)
    fastapi_app.include_router(tournaments_router)
    fastapi_app.include_router(users_router)
    fastapi_app.include_router(testing_router)
    fastapi_app.include_router(ai_router)
    fastapi_app.include_router(ai_usage_router)
    fastapi_app.include_router(matches_router)
    fastapi_app.include_router(admin_router)
    fastapi_app.include_router(admin_incidents_router)
    fastapi_app.include_router(incident_delivery_router)
    fastapi_app.include_router(feedback_router)
    fastapi_app.include_router(teams_router)
    fastapi_app.include_router(billing_router)
    fastapi_app.include_router(pricing_router)  # NEW: Pricing API
    fastapi_app.include_router(beta_access_router)
    fastapi_app.include_router(coach_notes_router)
    fastapi_app.include_router(moment_markers_router)
    fastapi_app.include_router(organizations_router)
    fastapi_app.include_router(organization_publication_router)
    fastapi_app.include_router(public_favorites_router)
    fastapi_app.include_router(organization_sponsor_placements_router)
    fastapi_app.include_router(organization_events_router)
    fastapi_app.include_router(organization_announcements_router)
    fastapi_app.include_router(organization_availability_router)
    fastapi_app.include_router(organization_attendance_router)
    fastapi_app.include_router(organization_selection_plans_router)
    fastapi_app.include_router(organization_notifications_router)
    fastapi_app.include_router(school_matches_router)
    fastapi_app.include_router(school_competitions_router)
    fastapi_app.include_router(school_statistics_router)
    fastapi_app.include_router(admin_agents.router)  # Added admin_agents router
    fastapi_app.include_router(ai_insight_review_router)  # Phase 8C

    # Honor both settings.IN_MEMORY_DB and CRICKSY_IN_MEMORY_DB=1
    use_in_memory = bool(getattr(settings, "IN_MEMORY_DB", False)) or (
        os.getenv("CRICKSY_IN_MEMORY_DB") == "1"
    )

    if use_in_memory:

        async def _in_memory_get_db() -> AsyncGenerator[_FakeSession, None]:
            yield _FakeSession()

        fastapi_app.dependency_overrides[db_get_db] = _in_memory_get_db  # type: ignore[index]
        with suppress(Exception):
            fastapi_app.dependency_overrides[gameplay_get_db] = _in_memory_get_db  # type: ignore[index]
        # Debugging: indicate in-memory wiring status
        try:
            print("DEBUG: create_app detected in-memory mode")
            print("DEBUG: enable_in_memory_crud_fn is", bool(enable_in_memory_crud_fn))
            print("DEBUG: InMemoryCrudRepoClass is", bool(InMemoryCrudRepoClass))
        except Exception:
            pass  # nosec
        if enable_in_memory_crud_fn is not None and InMemoryCrudRepoClass is not None:
            global _memory_repo
            if _memory_repo is None:
                _memory_repo = InMemoryCrudRepoClass()  # type: ignore[operator]
            enable_in_memory_crud_fn(_memory_repo)  # type: ignore[call-arg]

    @fastapi_app.on_event("startup")  # type: ignore[reportDeprecated]
    async def _init_db_event() -> None:  # type: ignore[reportUnusedFunction]
        import contextlib

        with contextlib.suppress(Exception):
            pass  # nosec

        # Create tables and seed a superuser for in-memory dev mode
        if bool(getattr(settings, "IN_MEMORY_DB", False)):
            from backend import security as sec
            from backend.sql_app import models
            from backend.sql_app.database import get_engine

            # Create all tables in the in-memory SQLite database
            engine = get_engine()
            async with engine.begin() as conn:
                await conn.run_sync(models.Base.metadata.create_all)
            print("[DEV] Created in-memory database tables")

            superuser = models.User(
                id="superuser-dev-id",
                email="admin@test.com",
                hashed_password=sec.get_password_hash("admin123"),
                is_active=True,
                is_superuser=True,
                role="org_pro",
            )
            sec.add_in_memory_user(superuser)
            print("[DEV] Seeded superuser: admin@test.com / admin123")

    @fastapi_app.on_event("startup")  # type: ignore[reportDeprecated]
    async def _startup_model_manager() -> None:  # type: ignore[reportUnusedFunction]
        """Start background model polling for automatic S3 model reloading."""
        from backend.services.model_manager import get_model_manager

        model_manager = get_model_manager()
        model_manager.start_background_polling()
        logging.info("ModelManager background polling started")

    @fastapi_app.on_event("shutdown")  # type: ignore[reportDeprecated]
    async def _shutdown_db_event() -> None:  # type: ignore[reportUnusedFunction]
        import contextlib

        # Shutdown ModelManager
        from backend.services.model_manager import get_model_manager

        get_model_manager().shutdown()

        # Dispose database connection pool
        with contextlib.suppress(Exception):
            await db.engine.dispose()  # nosec

    asgi_app = socketio.ASGIApp(sio, other_asgi_app=fastapi_app)
    return asgi_app, fastapi_app
