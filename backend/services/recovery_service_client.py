"""OR-3 HTTP-only worker. No application settings, ORM, or database access.

The server owns eligibility, retry accounting, leases and fencing. This client
persists intent before each write and never substitutes a new reservation for an
uncertain one. Local deadlines are conservative; server deadlines remain final.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOG = logging.getLogger("cricksy.recovery_worker")
SCOPES = [
    "monitor",
    "run:create",
    "reserve",
    "execute",
    "status",
    "finish",
    "heartbeat",
    "incident:report",
]
API = "/api/service/completion-recovery"
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
OUTCOMES = {
    "reserved",
    "processed",
    "failed",
    "review_required",
    "deferred",
    "interrupted",
    "deadline",
    "superseded",
}


class WorkerSettings(BaseSettings):
    """Standalone configuration; importing this module needs no DB or app key."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", populate_by_name=True)
    WORKER_ENABLED: bool = Field(default=False, alias="CRICKSY_RECOVERY_WORKER_ENABLED")
    WORKER_API_URL: str = Field(default="", alias="CRICKSY_RECOVERY_WORKER_API_URL")
    WORKER_PRINCIPAL_ID: str = Field(default="", alias="CRICKSY_RECOVERY_WORKER_PRINCIPAL_ID")
    WORKER_CREDENTIAL_FILE: Path | None = Field(
        default=None, alias="CRICKSY_RECOVERY_WORKER_CREDENTIAL_FILE"
    )
    WORKER_STATE_FILE: Path | None = Field(default=None, alias="CRICKSY_RECOVERY_WORKER_STATE_FILE")
    WORKER_POLL_SECONDS: float = Field(
        default=60, ge=1, le=300, alias="CRICKSY_RECOVERY_WORKER_POLL_SECONDS"
    )
    WORKER_JITTER_SECONDS: float = Field(
        default=5, ge=0, le=30, alias="CRICKSY_RECOVERY_WORKER_JITTER_SECONDS"
    )
    WORKER_MAX_ITEMS: int = Field(
        default=50, ge=1, le=50, alias="CRICKSY_RECOVERY_WORKER_MAX_ITEMS"
    )
    WORKER_ITEM_SECONDS: float = Field(
        default=30, gt=0, le=30, alias="CRICKSY_RECOVERY_WORKER_ITEM_SECONDS"
    )
    WORKER_RUN_SECONDS: float = Field(
        default=120, gt=0, le=120, alias="CRICKSY_RECOVERY_WORKER_RUN_SECONDS"
    )

    @model_validator(mode="after")
    def validate_worker(self):
        if self.WORKER_JITTER_SECONDS >= self.WORKER_POLL_SECONDS:
            raise ValueError("Worker jitter must be smaller than polling interval")
        if self.WORKER_ITEM_SECONDS > self.WORKER_RUN_SECONDS:
            raise ValueError("Worker item budget exceeds run budget")
        if self.WORKER_ENABLED:
            url = urlsplit(self.WORKER_API_URL)
            try:
                _ = url.port
                httpx.URL(self.WORKER_API_URL)
            except (ValueError, httpx.InvalidURL):
                raise ValueError("Invalid worker API origin") from None
            local = url.hostname in {"localhost", "127.0.0.1", "::1"}
            if (url.scheme != "https" and not (url.scheme == "http" and local)) or (
                not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
                or url.path not in {"", "/"}
            ):
                raise ValueError("Worker requires an HTTPS API origin (HTTP only on loopback)")
            if not IDENTIFIER.fullmatch(self.WORKER_PRINCIPAL_ID):
                raise ValueError("Worker principal identifier is required")
            for path in (self.WORKER_CREDENTIAL_FILE, self.WORKER_STATE_FILE):
                if path is None or not path.is_absolute():
                    raise ValueError("Worker requires absolute credential and state paths")
        return self


class WorkerStopped(Exception):
    """Only static reason codes may cross this exception boundary into logs."""


class UncertainResult(Exception):
    pass


class OperationDeferred(Exception):
    pass


def event(code: str) -> None:
    # Never log exception text, response bodies, identifiers, URLs or secrets.
    LOG.info("recovery_worker event=%s", code)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def request_id(run_id: str, phase: str, sequence: int = 0) -> str:
    digest = hashlib.sha256(f"{run_id}:{phase}:{sequence}".encode()).hexdigest()[:48]
    return f"{phase}-{digest}"


def private_read(path: Path, limit: int) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
            ):
                raise WorkerStopped("private_file_permissions")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise WorkerStopped("private_file_oversized")
            return data
    except WorkerStopped:
        raise
    except OSError:
        raise WorkerStopped("private_file_unavailable") from None


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    binding: str
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    phase: Literal["begin", "reserve", "execute", "finish"] = "begin"
    sequence: int = Field(default=0, ge=0, le=50)
    limit: int = Field(ge=1, le=50)
    deadline: dt.datetime
    item_deadline: dt.datetime | None = None
    attempt_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_validator(mode="after")
    def validate_intent(self):
        if self.deadline.tzinfo is None or (
            self.item_deadline and self.item_deadline.tzinfo is None
        ):
            raise ValueError("Journal deadlines must be timezone aware")
        if self.phase == "execute" and (not self.attempt_id or not self.item_deadline):
            raise ValueError("Execution requires durable reservation intent")
        return self


class Journal:
    """Single local owner; atomic intent replacement, never reservation refunds."""

    def __init__(self, path: Path, binding: str):
        self.path, self.binding = path, binding
        self.lock_fd: int | None = None

    def __enter__(self):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = self.path.parent.stat()
            if info.st_uid != os.geteuid() or info.st_mode & 0o077 or self.path.parent.is_symlink():
                raise WorkerStopped("journal_directory_permissions")
            self.lock_fd = os.open(
                str(self.path) + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
            )
            lock_info = os.fstat(self.lock_fd)
            if (
                not stat.S_ISREG(lock_info.st_mode)
                or lock_info.st_uid != os.geteuid()
                or lock_info.st_mode & 0o077
            ):
                raise WorkerStopped("journal_lock_permissions")
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, WorkerStopped):
            self.__exit__(None, None, None)
            raise WorkerStopped("journal_unavailable_or_owned") from None
        return self

    def __exit__(self, *_args):
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def load(self) -> Intent | None:
        if not self.path.exists() and not self.path.is_symlink():
            return None
        try:
            intent = Intent.model_validate_json(private_read(self.path, 16384))
            if intent.binding != self.binding:
                raise ValueError("Journal binding differs")
            return intent
        except (ValueError, WorkerStopped):
            raise WorkerStopped("journal_invalid") from None

    def save(self, intent: Intent | None) -> None:
        if self.lock_fd is None:
            raise WorkerStopped("journal_not_locked")
        temporary = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            if intent is None:
                self.path.unlink(missing_ok=True)
            else:
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w") as stream:
                    stream.write(intent.model_dump_json())
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            raise WorkerStopped("journal_write_failed") from None
        finally:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


class RecoveryServiceClient:
    def __init__(
        self,
        config: WorkerSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], dt.datetime] = utcnow,
    ):
        self.config, self.clock = config, clock
        self.http = httpx.AsyncClient(
            base_url=config.WORKER_API_URL or "https://disabled.invalid",
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=config.WORKER_ITEM_SECONDS,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
        )
        self.token = SecretStr("")
        self.expiry = dt.datetime.min.replace(tzinfo=dt.UTC)
        self.credential_fingerprint = ""

    async def aclose(self) -> None:
        self.token = SecretStr("")
        await self.http.aclose()

    async def _post(self, path: str, payload: dict, *, bearer: bool, timeout: float) -> dict:
        try:
            headers = {"Authorization": "Bearer " + self.token.get_secret_value()} if bearer else {}
            async with self.http.stream(
                "POST", path, json=payload, headers=headers, timeout=timeout
            ) as response:
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 65536:
                        raise WorkerStopped("response_oversized")
                try:
                    body = json.loads(data)
                except (ValueError, UnicodeDecodeError):
                    body = None
                if response.status_code in {401, 403}:
                    raise WorkerStopped("authorization_stopped")
                if response.status_code == 503:
                    if (
                        isinstance(body, dict)
                        and body.get("detail") == "Recovery service deadline exceeded"
                    ):
                        raise UncertainResult
                    raise WorkerStopped("service_disabled_or_unavailable")
                if response.status_code == 409:
                    raise OperationDeferred
                if response.status_code == 429 or response.status_code >= 500:
                    raise UncertainResult
                if response.status_code != 200 or not isinstance(body, dict):
                    raise WorkerStopped("protocol_rejected")
                return body
        except (httpx.HTTPError, TimeoutError):
            raise UncertainResult from None

    async def _authenticate(self, valid_for: float) -> None:
        path = self.config.WORKER_CREDENTIAL_FILE
        if path is None:
            raise WorkerStopped("credential_unconfigured")
        try:
            raw = private_read(path, 256).decode("ascii").strip()
        except UnicodeDecodeError:
            raise WorkerStopped("credential_invalid") from None
        if re.fullmatch(r"[A-Za-z0-9_-]{43,128}", raw) is None:
            raise WorkerStopped("credential_invalid")
        fingerprint = hashlib.sha256(raw.encode()).hexdigest()
        if (
            fingerprint == self.credential_fingerprint
            and (self.expiry - self.clock()).total_seconds() > valid_for + 2
        ):
            return
        self.token = SecretStr("")
        # Lost issuance responses cannot be recovered from hashes. A fresh nonce
        # may issue one replacement token; it never repeats a recovery mutation.
        for _ in range(2):
            try:
                body = await self._post(
                    "/api/service-auth/token",
                    {
                        "principal_id": self.config.WORKER_PRINCIPAL_ID,
                        "credential": raw,
                        "nonce": uuid.uuid4().hex,
                        "purpose": "completion-recovery",
                        "audience": "cricksy-recovery-api",
                        "scopes": SCOPES,
                    },
                    bearer=False,
                    timeout=self.config.WORKER_ITEM_SECONDS,
                )
                token = body.get("access_token")
                expiry = dt.datetime.fromisoformat(body.get("expires_at", ""))
                if (
                    not isinstance(token, str)
                    or re.fullmatch(r"crs_[A-Za-z0-9_-]{43}", token) is None
                    or expiry.tzinfo is None
                    or body.get("token_type") != "bearer"
                    or not isinstance(body.get("scopes"), list)
                    or set(body["scopes"]) != set(SCOPES)
                    or not valid_for + 2 < (expiry - self.clock()).total_seconds() <= 302
                ):
                    raise WorkerStopped("token_contract_invalid")
                self.token, self.expiry = SecretStr(token), expiry
                self.credential_fingerprint = fingerprint
                return
            except (UncertainResult, OperationDeferred):
                continue
            except (ValueError, TypeError):
                raise WorkerStopped("token_contract_invalid") from None
        raise UncertainResult

    async def operation(self, operation: str, payload: dict, *, timeout: float) -> dict:
        if not self.config.WORKER_ENABLED:
            raise WorkerStopped("worker_disabled")
        budget = min(timeout, self.config.WORKER_ITEM_SECONDS)
        if budget <= 0:
            raise UncertainResult
        try:
            async with asyncio.timeout(budget):
                await self._authenticate(budget)
                return await self._post(API + "/" + operation, payload, bearer=True, timeout=budget)
        except TimeoutError:
            raise UncertainResult from None


class RecoveryWorker:
    def __init__(
        self,
        config: WorkerSettings,
        client: RecoveryServiceClient,
        *,
        clock: Callable[[], dt.datetime] = utcnow,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.config, self.client, self.clock, self.monotonic = config, client, clock, monotonic
        self.stop = asyncio.Event()
        binding = hashlib.sha256(
            (config.WORKER_API_URL.rstrip("/") + "|" + config.WORKER_PRINCIPAL_ID).encode()
        ).hexdigest()
        self.journal = Journal(config.WORKER_STATE_FILE or Path("/disabled/journal"), binding)

    async def _call(self, operation: str, payload: dict, budget: float) -> dict:
        end = self.monotonic() + max(0, budget)
        for _ in range(2):
            try:
                return await self.client.operation(
                    operation, payload, timeout=end - self.monotonic()
                )
            except UncertainResult:
                continue
        raise UncertainResult

    async def _report(
        self, code: str, *, run_id: str | None = None, key: str | None = None
    ) -> None:
        result = await self._call(
            "heartbeat" if code == "alive" else "incidents",
            {
                "request_id": key or uuid.uuid4().hex,
                "run_id": run_id,
                "code": code,
            },
            self.config.WORKER_ITEM_SECONDS,
        )
        if result.get("recorded") is not True or result.get("code") != code:
            raise WorkerStopped("report_contract_invalid")

    @staticmethod
    def _snapshot(value: dict, intent: Intent) -> dict:
        outcomes = value.get("outcomes")
        selected = value.get("selected")
        if (
            value.get("run_id") != intent.run_id
            or value.get("state") not in {"running", "finished", "interrupted", "timed_out"}
            or type(selected) is not int
            or not 0 <= selected <= intent.limit
            or value.get("limit") != intent.limit
            or not isinstance(outcomes, dict)
            or not set(outcomes) <= OUTCOMES
            or any(type(n) is not int or n < 0 for n in outcomes.values())
            or sum(outcomes.values()) != selected
        ):
            raise WorkerStopped("run_contract_invalid")
        return value

    async def _status(self, intent: Intent) -> dict:
        # Status request IDs must be NEW: OR-2 otherwise returns an old receipt.
        return self._snapshot(
            await self._call(
                "status",
                {"request_id": uuid.uuid4().hex, "run_id": intent.run_id},
                self.config.WORKER_ITEM_SECONDS,
            ),
            intent,
        )

    async def poll_once(self) -> str:
        if not self.config.WORKER_ENABLED:
            return "disabled"
        intent = self.journal.load()
        resuming = intent is not None
        await self._report("alive")
        if self.stop.is_set():
            return "stopped"
        monitored = await self._call(
            "monitor", {"request_id": uuid.uuid4().hex}, self.config.WORKER_ITEM_SECONDS
        )
        if type(monitored.get("complete")) is not bool or monitored.get("scan_limit") != 250:
            raise WorkerStopped("monitor_contract_invalid")
        if self.stop.is_set():
            return "stopped"
        if not monitored["complete"]:
            event("monitor_scan_incomplete_backlog_unknown")
            await self._report("worker_error", key="scan-incomplete-" + uuid.uuid4().hex)
            if self.stop.is_set():
                return "stopped"
        if intent is None:
            # Monitoring counts never gate selection, including zero counts.
            intent = Intent(
                binding=self.journal.binding,
                run_id=uuid.uuid4().hex,
                limit=self.config.WORKER_MAX_ITEMS,
                deadline=self.clock() + dt.timedelta(seconds=self.config.WORKER_RUN_SECONDS),
            )
            self.journal.save(intent)
        run_end = self.monotonic() + min(
            self.config.WORKER_RUN_SECONDS, max(0, (intent.deadline - self.clock()).total_seconds())
        )
        item_end: float | None = None
        if resuming:
            try:
                current = await self._status(intent)
                if current["state"] != "running":
                    self.journal.save(None)
                    return "reconciled"
            except OperationDeferred:
                if intent.phase != "begin":
                    raise
        while not self.stop.is_set():
            remaining = min(
                run_end - self.monotonic(), (intent.deadline - self.clock()).total_seconds()
            )
            if remaining <= 0:
                if intent.phase == "begin":
                    try:
                        await self._status(intent)
                    except OperationDeferred:
                        self.journal.save(None)  # confirmed no run was ever created
                        return "not_started"
                intent.phase = "finish"
                self.journal.save(intent)
            if intent.phase == "begin":
                try:
                    created = self._snapshot(
                        await self._call(
                            "runs",
                            {
                                "request_id": request_id(intent.run_id, "begin"),
                                "run_id": intent.run_id,
                                "limit": intent.limit,
                            },
                            remaining,
                        ),
                        intent,
                    )
                except OperationDeferred:
                    event("run_paused_or_contended")
                    return "deferred"
                if created["state"] != "running":
                    self.journal.save(None)
                    return "reconciled"
                intent.phase = "reserve"
                self.journal.save(intent)
            elif intent.phase == "reserve":
                if intent.sequence >= min(intent.limit, self.config.WORKER_MAX_ITEMS):
                    intent.phase = "finish"
                    self.journal.save(intent)
                    continue
                if intent.item_deadline is None:
                    intent.item_deadline = min(
                        intent.deadline,
                        self.clock() + dt.timedelta(seconds=self.config.WORKER_ITEM_SECONDS),
                    )
                    self.journal.save(intent)
                if item_end is None:
                    item_end = self.monotonic() + min(
                        self.config.WORKER_ITEM_SECONDS,
                        (intent.item_deadline - self.clock()).total_seconds(),
                    )
                item_remaining = min(
                    remaining,
                    item_end - self.monotonic(),
                    (intent.item_deadline - self.clock()).total_seconds(),
                )
                if item_remaining <= 0:
                    intent.phase = "finish"
                    self.journal.save(intent)
                    continue
                body = await self._call(
                    "reserve",
                    {
                        "request_id": request_id(intent.run_id, "reserve", intent.sequence),
                        "run_id": intent.run_id,
                    },
                    item_remaining,
                )
                if "reservation" not in body:
                    raise WorkerStopped("reservation_contract_invalid")
                reservation = body.get("reservation")
                if reservation is None:
                    intent.phase = "finish"
                elif (
                    not isinstance(reservation, dict)
                    or reservation.get("run_id") != intent.run_id
                    or not isinstance(reservation.get("id"), str)
                    or not IDENTIFIER.fullmatch(reservation["id"])
                ):
                    raise WorkerStopped("reservation_contract_invalid")
                else:
                    intent.attempt_id, intent.phase = reservation["id"], "execute"
                self.journal.save(intent)
            elif intent.phase == "execute":
                if item_end is None and intent.item_deadline is not None:
                    item_end = self.monotonic() + min(
                        self.config.WORKER_ITEM_SECONDS,
                        (intent.item_deadline - self.clock()).total_seconds(),
                    )
                item_remaining = (
                    min(
                        remaining,
                        item_end - self.monotonic(),
                        (intent.item_deadline - self.clock()).total_seconds(),
                    )
                    if intent.item_deadline and item_end is not None
                    else 0
                )
                if item_remaining <= 0:
                    intent.phase = "finish"
                    self.journal.save(intent)
                    continue
                result = await self._call(
                    "execute",
                    {
                        "request_id": request_id(intent.run_id, "execute", intent.sequence),
                        "run_id": intent.run_id,
                        "attempt_id": intent.attempt_id,
                    },
                    item_remaining,
                )
                outcome = result.get("outcome")
                if outcome not in OUTCOMES - {"reserved"}:
                    raise WorkerStopped("execution_contract_invalid")
                if outcome in {"failed", "review_required"}:
                    await self._report(
                        "dispatch_failed" if outcome == "failed" else "review_required",
                        run_id=intent.run_id,
                        key=request_id(intent.run_id, "incident", intent.sequence),
                    )
                intent.sequence += 1
                item_end = None
                intent.phase, intent.attempt_id, intent.item_deadline = "reserve", None, None
                self.journal.save(intent)
            else:
                # Metadata cleanup may be retried on later polls after the run
                # deadline. It cannot select/execute work or refund reservations.
                result = self._snapshot(
                    await self._call(
                        "finish",
                        {
                            "request_id": request_id(intent.run_id, "finish"),
                            "run_id": intent.run_id,
                        },
                        self.config.WORKER_ITEM_SECONDS,
                    ),
                    intent,
                )
                if result["state"] == "running":
                    raise WorkerStopped("finish_contract_invalid")
                self.journal.save(None)
                return "finished"
        return "stopped"

    def poll_delay(self) -> float:
        return max(
            1.0,
            self.config.WORKER_POLL_SECONDS
            + secrets.SystemRandom().uniform(
                -self.config.WORKER_JITTER_SECONDS, self.config.WORKER_JITTER_SECONDS
            ),
        )

    async def run_forever(self, *, once: bool = False) -> str:
        if not self.config.WORKER_ENABLED:
            event("worker_disabled")
            return "disabled"
        with self.journal:
            while not self.stop.is_set():
                try:
                    result = await self.poll_once()
                    event(result)
                except (UncertainResult, OperationDeferred):
                    result = "uncertain"
                    event("result_uncertain_or_deferred_journal_retained")
                    try:
                        await self._report("worker_error")
                    except (UncertainResult, OperationDeferred):
                        event("failure_record_unconfirmed")
                if once or self.stop.is_set():
                    return result
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.stop.wait(), self.poll_delay())
        return "stopped"
