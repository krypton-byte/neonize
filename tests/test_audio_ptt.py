import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from neonize.aioze.client import NewAClient
from neonize.client import NewClient
from neonize.proto.Neonize_pb2 import UploadResponse
from neonize.utils.enum import MediaType, MediaTypeToMMS
from neonize.utils.ffmpeg import (
    AFFmpeg,
    FFmpeg,
    _compute_waveform,
    is_ogg_opus,
    safe_duration_seconds,
)


def _ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _synth_audio(fmt_args: list[str]) -> bytes:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            *fmt_args,
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    return proc.stdout


def _fake_upload_response() -> UploadResponse:
    return UploadResponse(
        url="https://mmg.whatsapp.net/v/t62.7117-24/fake",
        DirectPath="/v/t62.7117-24/fake",
        MediaKey=b"k" * 32,
        FileEncSHA256=b"e" * 32,
        FileSHA256=b"s" * 32,
        FileLength=123,
    )


def test_enum_recognizes_application_ogg_as_audio():
    assert MediaTypeToMMS.from_mime("application/ogg") == MediaTypeToMMS.MediaAudio
    assert MediaTypeToMMS.from_mime("audio/ogg; codecs=opus") == MediaTypeToMMS.MediaAudio


def test_compute_waveform_and_safe_duration():
    assert _compute_waveform(b"") == b""
    silent = b"\x00\x00" * 128
    assert _compute_waveform(silent) == bytes(64)

    pcm = b"".join((i % 2000).to_bytes(2, "little", signed=True) for i in range(640))
    wf = _compute_waveform(pcm)
    assert len(wf) == 64
    assert all(0 <= b <= 100 for b in wf)
    assert max(wf) == 100

    assert safe_duration_seconds(SimpleNamespace(format=SimpleNamespace(duration=None))) == 0
    assert safe_duration_seconds(SimpleNamespace(format=SimpleNamespace(duration="2.6"))) == 3
    assert safe_duration_seconds(SimpleNamespace(format=SimpleNamespace(duration=-1.0))) == 0


@pytest.mark.skipif(not _ffmpeg_available(), reason="ffmpeg/ffprobe not installed")
def test_from_magic_and_sync_build_audio_message():
    mp3_bytes = _synth_audio(["-c:a", "libmp3lame", "-f", "mp3"])
    opus_bytes = _synth_audio(["-c:a", "libopus", "-ar", "48000", "-ac", "1", "-f", "ogg"])

    # Real OGG/Opus bytes must resolve to MediaAudio (not MediaDocument)
    assert MediaType.from_magic(opus_bytes) == MediaType.MediaAudio

    with FFmpeg(mp3_bytes) as ff_mp3:
        assert not is_ogg_opus(ff_mp3.extract_info())
    with FFmpeg(opus_bytes) as ff_opus:
        assert is_ogg_opus(ff_opus.extract_info())

    client = NewClient.__new__(NewClient)
    client.upload = MagicMock(return_value=_fake_upload_response())

    # 1) ptt=True with MP3 -> converted to OGG Opus, uploaded as MediaAudio
    msg_mp3_ptt = client.build_audio_message(mp3_bytes, ptt=True)
    uploaded_bytes, uploaded_type = client.upload.call_args.args
    assert uploaded_type == MediaType.MediaAudio
    assert uploaded_bytes != mp3_bytes
    with FFmpeg(uploaded_bytes) as ff_conv:
        assert is_ogg_opus(ff_conv.extract_info())
    assert msg_mp3_ptt.audioMessage.mimetype == "audio/ogg; codecs=opus"
    assert msg_mp3_ptt.audioMessage.PTT is True
    assert msg_mp3_ptt.audioMessage.seconds >= 1
    assert len(msg_mp3_ptt.audioMessage.waveform) == 64

    # 2) ptt=True with OGG Opus -> not re-encoded, uploaded as MediaAudio
    client.upload.reset_mock()
    msg_opus_ptt = client.build_audio_message(opus_bytes, ptt=True)
    uploaded_bytes, uploaded_type = client.upload.call_args.args
    assert uploaded_type == MediaType.MediaAudio
    assert uploaded_bytes == opus_bytes
    assert msg_opus_ptt.audioMessage.mimetype == "audio/ogg; codecs=opus"
    assert msg_opus_ptt.audioMessage.PTT is True
    assert len(msg_opus_ptt.audioMessage.waveform) == 64

    # 3) ptt=False with MP3 -> keeps original bytes & audio/mpeg, uploaded as MediaAudio
    client.upload.reset_mock()
    msg_mp3_audio = client.build_audio_message(mp3_bytes, ptt=False)
    uploaded_bytes, uploaded_type = client.upload.call_args.args
    assert uploaded_type == MediaType.MediaAudio
    assert uploaded_bytes == mp3_bytes
    assert msg_mp3_audio.audioMessage.mimetype == "audio/mpeg"
    assert msg_mp3_audio.audioMessage.PTT is False
    assert msg_mp3_audio.audioMessage.waveform == b""


@pytest.mark.skipif(not _ffmpeg_available(), reason="ffmpeg/ffprobe not installed")
@pytest.mark.anyio
async def test_async_build_audio_message():
    mp3_bytes = _synth_audio(["-c:a", "libmp3lame", "-f", "mp3"])
    opus_bytes = _synth_audio(["-c:a", "libopus", "-ar", "48000", "-ac", "1", "-f", "ogg"])

    async with AFFmpeg(mp3_bytes) as ff_mp3:
        assert not is_ogg_opus(await ff_mp3.extract_info())
    async with AFFmpeg(opus_bytes) as ff_opus:
        assert is_ogg_opus(await ff_opus.extract_info())

    client = NewAClient.__new__(NewAClient)
    client.upload = AsyncMock(return_value=_fake_upload_response())

    msg_mp3_ptt = await client.build_audio_message(mp3_bytes, ptt=True)
    uploaded_bytes, uploaded_type = client.upload.call_args.args
    assert uploaded_type == MediaType.MediaAudio
    assert uploaded_bytes != mp3_bytes
    async with AFFmpeg(uploaded_bytes) as ff_conv:
        assert is_ogg_opus(await ff_conv.extract_info())
    assert msg_mp3_ptt.audioMessage.mimetype == "audio/ogg; codecs=opus"
    assert msg_mp3_ptt.audioMessage.PTT is True
    assert msg_mp3_ptt.audioMessage.seconds >= 1
    assert len(msg_mp3_ptt.audioMessage.waveform) == 64

    client.upload.reset_mock()
    msg_opus_ptt = await client.build_audio_message(opus_bytes, ptt=True)
    uploaded_bytes, uploaded_type = client.upload.call_args.args
    assert uploaded_type == MediaType.MediaAudio
    assert uploaded_bytes == opus_bytes
    assert msg_opus_ptt.audioMessage.mimetype == "audio/ogg; codecs=opus"
    assert msg_opus_ptt.audioMessage.PTT is True
    assert len(msg_opus_ptt.audioMessage.waveform) == 64
