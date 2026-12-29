# ABOUTME: Finalize-aligned PCM and ASR result dump for AsyncASRBaseExtension.
# ABOUTME: Segments follow handled asr_finalize order with dedicated basename indices.
#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0.
# See the LICENSE file for more information.
#
from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import aiofiles
from ten_runtime import AudioFrame

from .const import PROPERTY_KEY_METADATA, PROPERTY_KEY_SESSION_ID

_DUMP_FILE_PREFIX = "asr_finalize_dump_"
_UNSAFE_SESSION_RE = re.compile(r'[\\/:*?"<>|\0]')


def _safe_session_token(session_id: str) -> str:
    cleaned = _UNSAFE_SESSION_RE.sub("_", session_id.strip())
    return cleaned or "unknown"


def _session_id_from_frame_metadata(audio_frame: AudioFrame) -> str | None:
    metadata_raw, _ = audio_frame.get_property_to_json(PROPERTY_KEY_METADATA)
    if not metadata_raw:
        return None
    try:
        metadata = json.loads(metadata_raw)
    except json.JSONDecodeError:
        return None
    session_id = metadata.get(PROPERTY_KEY_SESSION_ID)
    if isinstance(session_id, str) and session_id:
        return session_id
    return None


@dataclass(frozen=True)
class _AppendPcm:
    payload: bytes


@dataclass(frozen=True)
class _SetSessionId:
    session_id: str


@dataclass(frozen=True)
class _AppendJsonl:
    line: str


@dataclass(frozen=True)
class _Seal:
    mode: Literal["advance", "tail"]


@dataclass(frozen=True)
class _Shutdown:
    pass


_DumperCommand = _AppendPcm | _SetSessionId | _AppendJsonl | _Seal | _Shutdown


class FinalizeAlignedDumper:
    def __init__(
        self,
        dump_dir: str,
        log_warn: Callable[[str], None],
    ) -> None:
        self._dump_dir = dump_dir
        self._log_warn = log_warn
        self._queue: asyncio.Queue[_DumperCommand | None] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._closed = False

    async def start(self) -> None:
        os.makedirs(self._dump_dir, exist_ok=True)
        self._worker_task = asyncio.create_task(self._run_worker())

    async def append_pcm(self, audio_frame: AudioFrame) -> None:
        if self._closed:
            return
        payload = audio_frame.get_buf()
        if not payload:
            return
        session_id = _session_id_from_frame_metadata(audio_frame)
        if session_id:
            await self._enqueue(_SetSessionId(session_id))
        await self._enqueue(_AppendPcm(payload))

    async def append_jsonl(self, payload: dict) -> None:
        if self._closed:
            return
        await self._enqueue(
            _AppendJsonl(json.dumps(payload, ensure_ascii=False) + "\n")
        )

    async def on_asr_finalize(self, session_id: str | None) -> None:
        if self._closed:
            return
        if session_id:
            await self._enqueue(_SetSessionId(session_id))
        await self._enqueue(_Seal(mode="advance"))

    async def on_stop_flush(self) -> None:
        if self._closed:
            return
        await self._enqueue(_Seal(mode="tail"))
        await self._shutdown_worker()

    async def _enqueue(self, command: _DumperCommand) -> None:
        await self._queue.put(command)

    async def _shutdown_worker(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._queue.put(None)
        if self._worker_task is not None:
            await self._worker_task
            self._worker_task = None

    async def _run_worker(self) -> None:
        state = _DumperWorkerState(self._dump_dir, self._log_warn)
        while True:
            command = await self._queue.get()
            if command is None:
                break
            try:
                await state.handle(command)
            except Exception as error:  # noqa: BLE001 - dump failures must not propagate.
                self._log_warn(f"finalize_aligned_dumper: {error}")


class _DumperWorkerState:
    def __init__(self, dump_dir: str, log_warn: Callable[[str], None]) -> None:
        self._dump_dir = dump_dir
        self._log_warn = log_warn
        self._next_finalize_id = "0"
        self._session_id: str | None = None
        self._pcm_file: aiofiles.threadpool.binary.AsyncBufferedIOBase | None = None
        self._jsonl_file: aiofiles.threadpool.text.AsyncTextIOWrapper | None = None
        self._pcm_bytes = 0
        self._jsonl_lines = 0
        self._pending_pcm: list[bytes] = []
        self._pending_jsonl: list[str] = []

    async def handle(self, command: _DumperCommand) -> None:
        match command:
            case _SetSessionId(session_id=session_id):
                await self._set_session_id(session_id)
            case _AppendPcm(payload=payload):
                await self._append_pcm(payload)
            case _AppendJsonl(line=line):
                await self._append_jsonl(line)
            case _Seal(mode=mode):
                await self._seal(advance=mode == "advance")

    async def _set_session_id(self, session_id: str) -> None:
        if self._session_id == session_id:
            return
        self._session_id = session_id
        await self._ensure_open_files()

    async def _append_pcm(self, payload: bytes) -> None:
        if self._session_id is None:
            self._pending_pcm.append(payload)
            return
        await self._open_pcm_if_needed()
        assert self._pcm_file is not None
        await self._pcm_file.write(payload)
        self._pcm_bytes += len(payload)

    async def _append_jsonl(self, line: str) -> None:
        if self._session_id is None:
            self._pending_jsonl.append(line)
            return
        await self._open_jsonl_if_needed()
        assert self._jsonl_file is not None
        await self._jsonl_file.write(line)
        self._jsonl_lines += 1

    async def _open_pcm_if_needed(self) -> None:
        if self._session_id is None or self._pcm_file is not None:
            return
        pcm_path = self._segment_path(".pcm")
        self._pcm_file = await aiofiles.open(pcm_path, mode="ab")
        for chunk in self._pending_pcm:
            await self._pcm_file.write(chunk)
            self._pcm_bytes += len(chunk)
        self._pending_pcm.clear()

    async def _open_jsonl_if_needed(self) -> None:
        if self._session_id is None or self._jsonl_file is not None:
            return
        jsonl_path = self._segment_path(".jsonl")
        self._jsonl_file = await aiofiles.open(jsonl_path, mode="a", encoding="utf-8")
        for pending_line in self._pending_jsonl:
            await self._jsonl_file.write(pending_line)
            self._jsonl_lines += 1
        self._pending_jsonl.clear()

    async def _ensure_open_files(self) -> None:
        await self._open_pcm_if_needed()
        await self._open_jsonl_if_needed()

    def _segment_path(self, suffix: str) -> str:
        assert self._session_id is not None
        token = _safe_session_token(self._session_id)
        basename = f"{_DUMP_FILE_PREFIX}{token}_{self._next_finalize_id}{suffix}"
        return os.path.join(self._dump_dir, basename)

    async def _seal(self, *, advance: bool) -> None:
        await self._ensure_open_files()
        await self._close_segment_files()
        self._pending_pcm.clear()
        self._pending_jsonl.clear()
        self._pcm_bytes = 0
        self._jsonl_lines = 0
        if advance:
            self._next_finalize_id = str(int(self._next_finalize_id) + 1)

    async def _close_segment_files(self) -> None:
        pcm_path = self._segment_path(".pcm") if self._session_id else None
        jsonl_path = self._segment_path(".jsonl") if self._session_id else None

        if self._pcm_file is not None:
            await self._pcm_file.close()
            self._pcm_file = None
        if self._jsonl_file is not None:
            await self._jsonl_file.close()
            self._jsonl_file = None

        if pcm_path and self._pcm_bytes == 0 and os.path.exists(pcm_path):
            try:
                os.remove(pcm_path)
            except OSError as error:
                self._log_warn(
                    f"finalize_aligned_dumper: remove empty pcm failed: {error}"
                )
        if jsonl_path and self._jsonl_lines == 0 and os.path.exists(jsonl_path):
            try:
                os.remove(jsonl_path)
            except OSError as error:
                self._log_warn(
                    f"finalize_aligned_dumper: remove empty jsonl failed: {error}"
                )
