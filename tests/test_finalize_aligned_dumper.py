# ABOUTME: Tests finalize-aligned ASR dump segmentation in AsyncASRBaseExtension.
# ABOUTME: Asserts segment files at public audio and asr_finalize boundaries.
#
# Copyright © 2025 Agora
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0, with certain conditions.
#

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from ten_ai_base import AsyncASRBaseExtension
from ten_ai_base.const import DATA_IN_ASR_FINALIZE
from ten_ai_base.struct import ASRResult
from ten_runtime import Data


class _AudioFrame:
    def __init__(self, buf: bytes, session_id: str | None = "sess-1"):
        self._buf = buf
        self._session_id = session_id

    def get_buf(self) -> bytes:
        return self._buf

    def get_property_to_json(self, key):
        if key != "metadata" or self._session_id is None:
            return None, None
        return json.dumps({"session_id": self._session_id}), None


class _DumpASRExtension(AsyncASRBaseExtension):
    def vendor(self) -> str:
        return "mock_vendor"

    async def start_connection(self) -> None:
        return None

    def is_connected(self) -> bool:
        return True

    async def stop_connection(self) -> None:
        return None

    async def send_audio(self, frame, session_id: str | None) -> bool:
        return True

    async def finalize(self, session_id: str | None) -> None:
        return None

    def input_audio_sample_rate(self) -> int:
        return 16000


@pytest.fixture
def dump_dir(tmp_path: Path) -> Path:
    return tmp_path / "asr_finalize_dump"


async def _init_ext(dump_dir: Path, *, dump: bool = True) -> _DumpASRExtension:
    ext = _DumpASRExtension("mock_asr")
    ext.ten_env = MagicMock()
    ext.ten_env.log_warn = MagicMock()
    ext.ten_env.log_info = MagicMock()
    ext.ten_env.log_debug = MagicMock()
    ext.ten_env.send_data = AsyncMock()

    async def _get_bool(name: str):
        if name == "auto_connect":
            return False, None
        if name == "dump":
            return dump, None
        return False, "missing"

    async def _get_string(name: str):
        if name == "dump_path":
            return str(dump_dir.parent), None
        return "", "missing"

    ext.ten_env.get_property_bool = AsyncMock(side_effect=_get_bool)
    ext.ten_env.get_property_string = AsyncMock(side_effect=_get_string)
    await ext.on_init(ext.ten_env)
    await asyncio.sleep(0)
    return ext


def _asr_result(text: str, *, final: bool = False) -> ASRResult:
    return ASRResult(
        text=text,
        final=final,
        start_ms=0,
        duration_ms=100,
        language="en",
    )


def _finalize_data(finalize_id: str = "999") -> Data:
    data = Data.create(DATA_IN_ASR_FINALIZE)
    data.set_property_string("finalize_id", finalize_id)
    data.set_property_from_json(
        None,
        json.dumps({"finalize_id": finalize_id, "metadata": {"session_id": "sess-1"}}),
    )
    return data


def test_finalize_aligned_dump_segments(tmp_path: Path, dump_dir: Path):
    asyncio.run(async_test_finalize_aligned_dump_segments(tmp_path, dump_dir))


async def async_test_finalize_aligned_dump_segments(tmp_path: Path, dump_dir: Path):
    ext = await _init_ext(dump_dir)

    await ext.on_audio_frame(ext.ten_env, _AudioFrame(b"\x01\x02"))
    await ext.on_audio_frame(ext.ten_env, _AudioFrame(b"\x03\x04"))

    await ext.send_asr_result(_asr_result("r1"))
    await ext.send_asr_result(_asr_result("r2"))

    await ext.on_data(ext.ten_env, _finalize_data("ignored-id"))

    await ext.on_audio_frame(ext.ten_env, _AudioFrame(b"\x05"))
    ext.set_finalize_silence_duration_ms(800)
    await ext.send_asr_result(_asr_result("r3"))

    await ext.on_stop(ext.ten_env)

    pcm0 = dump_dir / "asr_finalize_dump_sess-1_0.pcm"
    jsonl0 = dump_dir / "asr_finalize_dump_sess-1_0.jsonl"
    pcm1 = dump_dir / "asr_finalize_dump_sess-1_1.pcm"
    jsonl1 = dump_dir / "asr_finalize_dump_sess-1_1.jsonl"

    assert pcm0.read_bytes() == b"\x01\x02\x03\x04"
    lines0 = jsonl0.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines0) == 2
    assert json.loads(lines0[0])["text"] == "r1"

    assert pcm1.read_bytes() == b"\x05"
    result1 = json.loads(jsonl1.read_text(encoding="utf-8").strip())
    assert result1["text"] == "r3"
    assert result1["silence_duration_ms"] == 800


def test_finalize_aligned_dump_disabled(tmp_path: Path, dump_dir: Path):
    asyncio.run(async_test_finalize_aligned_dump_disabled(dump_dir))


async def async_test_finalize_aligned_dump_disabled(dump_dir: Path):
    ext = await _init_ext(dump_dir, dump=False)
    assert ext._finalize_dumper is None

    await ext.on_audio_frame(ext.ten_env, _AudioFrame(b"\x01"))
    await ext.on_data(ext.ten_env, _finalize_data())
    await ext.on_stop(ext.ten_env)

    assert not dump_dir.exists() or list(dump_dir.iterdir()) == []


def test_finalize_aligned_dump_silence_duration_resets(dump_dir: Path):
    asyncio.run(async_test_finalize_aligned_dump_silence_duration_resets(dump_dir))


async def async_test_finalize_aligned_dump_silence_duration_resets(
    dump_dir: Path,
):
    ext = await _init_ext(dump_dir)

    await ext.on_audio_frame(ext.ten_env, _AudioFrame(b"\x01"))
    await ext.send_asr_result(_asr_result("before-finalize"))

    ext.set_finalize_silence_duration_ms(800)
    await ext.send_asr_result(_asr_result("final", final=True))
    await ext.send_asr_result(_asr_result("next-turn"))
    await ext.on_stop(ext.ten_env)

    jsonl = dump_dir / "asr_finalize_dump_sess-1_0.jsonl"
    values = [
        json.loads(line)["silence_duration_ms"]
        for line in jsonl.read_text(encoding="utf-8").splitlines()
    ]
    assert values == [0, 800, 0]
