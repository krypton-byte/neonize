import array
import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from enum import Enum

from .iofile import (
    URL_MATCH,
    TemporaryFile,
    get_bytes_from_name_or_url,
    get_bytes_from_name_or_url_async,
)

log = logging.getLogger(__name__)


# -- Startup diagnostic ------------------------------------------------------

_ffmpeg_checked = False


def check_ffmpeg_available() -> bool:
    """Check whether ``ffmpeg`` and ``ffprobe`` are on the system PATH.

    Returns *True* if both binaries are found, *False* otherwise.  The check
    is performed only once per process; subsequent calls return the cached
    result.

    A warning is logged when the tools are missing so that users see a clear
    message before a media operation fails with an obscure ``FileNotFoundError``.
    """
    global _ffmpeg_checked  # noqa: PLW0603
    if _ffmpeg_checked:
        return True
    _ffmpeg_checked = True

    ffmpeg_found = shutil.which("ffmpeg") is not None
    ffprobe_found = shutil.which("ffprobe") is not None
    if not (ffmpeg_found and ffprobe_found):
        missing = []
        if not ffmpeg_found:
            missing.append("ffmpeg")
        if not ffprobe_found:
            missing.append("ffprobe")
        log.warning(
            "neonize: %s not found on PATH -- media operations "
            "(stickers, voice notes, video, thumbnails) will fail.  "
            "Install FFmpeg: https://ffmpeg.org/download.html",
            " and ".join(missing),
        )
        return False
    return True


class ImageFormat(Enum):
    """
    Enumeration for image formats.

    Attributes:
        JPG (str): JPEG format identifier.
        PNG (str): PNG format identifier.
    """

    JPG = "mjpeg"
    PNG = "apng"


@dataclass
class Stream:
    """
    Data class representing a stream in multimedia.

    Attributes:
        index (int): Index of the stream.
        codec_type (str): Type of codec used in the stream.
        avg_frame_rate (str): Average frame rate of the stream.
        codec_tag_string (str): Codec tag string.
        start_pts (int): Starting presentation timestamp.
        tags (dict): Tags associated with the stream.
        extradata_size (int): Size of the extra data.
        start_time (str): Start time of the stream.
        disposition (dict): Disposition of the stream.
        codec_tag (str): Codec tag.
        time_base (str): Time base.
        codec_long_name (str): Long name of the codec.
        codec_name (str): Name of the codec.
        r_frame_rate (str): Real frame rate.
        closed_captions (Optional[int]): Closed captions (Video field).
        color_range (Optional[str]): Color range.
        display_aspect_ratio (Optional[str]): Display aspect ratio.
        color_transfer (Optional[str]): Color transfer.
        is_avc (Optional[str]): AVC flag.
        color_primaries (Optional[str]): Color primaries.
        film_grain (Optional[int]): Film grain.
        color_space (Optional[str]): Color space.
        refs (Optional[int]): Number of reference frames.
        level (Optional[int]): Codec level.
        nal_length_size (Optional[str]): NAL length size.
        chroma_location (Optional[str]): Chroma location.
        has_b_frames (Optional[int]): B-frames flag.
        pix_fmt (Optional[str]): Pixel format.
        sample_aspect_ratio (Optional[str]): Sample aspect ratio.
        bits_per_raw_sample (Optional[str]): Bits per raw sample.
        profile (Optional[str]): Codec profile.
        field_order (Optional[str]): Field order.
        width (Optional[int]): Width of the video frame.
        height (Optional[int]): Height of the video frame.
        coded_width (Optional[int]): Coded width of the video frame.
        coded_height (Optional[int]): Coded height of the video frame.
        bits_per_sample (Optional[int]): Bits per sample (Audio field).
        sample_fmt (Optional[str]): Sample format.
        channel_layout (Optional[str]): Channel layout.
        initial_padding (Optional[int]): Initial padding.
        channels (Optional[int]): Number of channels.
        sample_rate (Optional[str]): Sample rate.
    """

    index: int
    codec_type: str
    avg_frame_rate: str
    codec_tag_string: str
    start_pts: int
    tags: dict
    extradata_size: int
    start_time: str
    disposition: dict
    codec_tag: str
    time_base: str
    codec_long_name: str
    codec_name: str
    r_frame_rate: str
    closed_captions: int | None = None
    color_range: str | None = None
    display_aspect_ratio: str | None = None
    color_transfer: str | None = None
    is_avc: str | None = None
    color_primaries: str | None = None
    film_grain: int | None = None
    color_space: str | None = None
    refs: int | None = None
    level: int | None = None
    nal_length_size: str | None = None
    chroma_location: str | None = None
    has_b_frames: int | None = None
    pix_fmt: str | None = None
    sample_aspect_ratio: str | None = None
    bits_per_raw_sample: str | None = None
    profile: str | None = None
    field_order: str | None = None
    width: int | None = None
    height: int | None = None
    coded_width: int | None = None
    coded_height: int | None = None
    bits_per_sample: int | None = None
    sample_fmt: str | None = None
    channel_layout: str | None = None
    initial_padding: int | None = None
    channels: int | None = None
    sample_rate: str | None = None


@dataclass
class Format:
    """
    Data class representing the format of multimedia content.

    Attributes:
        filename (str): Name of the file.
        nb_streams (int): Number of streams in the file.
        nb_programs (int): Number of programs in the file.
        format_name (str): Name of the format.
        format_long_name (str): Long name of the format.
        start_time (float): Start time of the format.
        duration (float): Duration of the content.
        size (int): Size of the file in bytes.
        probe_score (int): Probe score of the file.
        tags (dict): Tags associated with the format.
    """

    filename: str
    nb_streams: int
    nb_programs: int
    format_name: str
    format_long_name: str
    start_time: float
    duration: float
    size: int
    probe_score: int
    tags: dict

    def __post_init__(self):
        for k, field in self.__class__.__dataclass_fields__.items():
            try:
                setattr(self, k, field.type(getattr(self, k)))
            except Exception as e:
                log.warning(f"{k} field: {e}")


@dataclass
class FFProbeInfo:
    """
    Data class representing FFProbe information for a media file.

    Attributes:
        format (Format): The format information of the media file.
        streams (List[Stream]): List of streams in the media file.
    """

    format: Format
    streams: list[Stream]


def _write_bytes(path: str | os.PathLike[str], data: bytes) -> None:
    with open(path, "wb") as file:
        file.write(data)


def _read_and_remove(path: str) -> bytes:
    try:
        with open(path, "rb") as file:
            return file.read()
    finally:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def _opus_cmd(src: str, dst: str) -> list[str]:
    return [
        "ffmpeg",
        "-y",
        "-i",
        src,
        "-vn",
        "-c:a",
        "libopus",
        "-ar",
        "48000",
        "-ac",
        "1",
        "-b:a",
        "32k",
        "-f",
        "ogg",
        dst,
    ]


def _waveform_cmd(src: str) -> list[str]:
    return [
        "ffmpeg",
        "-i",
        src,
        "-vn",
        "-ac",
        "1",
        "-ar",
        "8000",
        "-f",
        "s16le",
        "pipe:1",
    ]


def is_ogg_opus(info: FFProbeInfo) -> bool:
    """Return True if the probed media uses an OGG container with an Opus audio stream."""
    fmt_names = (info.format.format_name or "").lower().split(",")
    if "ogg" not in fmt_names:
        return False
    return any(
        s.codec_type == "audio" and (s.codec_name or "").lower() == "opus" for s in info.streams
    )


def safe_duration_seconds(info: FFProbeInfo) -> int:
    """Safely extract integer duration in seconds from FFProbeInfo, defaulting to 0."""
    duration = getattr(info.format, "duration", None)
    if duration is None:
        return 0
    try:
        val = float(duration)
    except (TypeError, ValueError):
        return 0
    return max(0, int(round(val)))


def _compute_waveform(pcm_s16le: bytes, bars: int = 64) -> bytes:
    """Compute a 64-byte WhatsApp-style audio waveform (values 0..100) from s16le PCM."""
    if len(pcm_s16le) < 2 or bars <= 0:
        return b""
    samples = array.array("h")
    usable = len(pcm_s16le) - (len(pcm_s16le) % 2)
    samples.frombytes(pcm_s16le[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    if n == 0:
        return b""
    raw_bars: list[float] = []
    for i in range(bars):
        start = (i * n) // bars
        end = ((i + 1) * n) // bars
        if end <= start:
            end = min(n, start + 1)
        chunk = samples[start:end]
        raw_bars.append(sum(abs(x) for x in chunk) / len(chunk))
    peak = max(raw_bars)
    if peak <= 0:
        return bytes(bars)
    return bytes(min(100, int(round((val / peak) * 100))) for val in raw_bars)


class AFFmpeg:
    def __init__(self, data: bytes | str, prefix: str | None = None) -> None:
        """
        Initializes the FFmpeg class. If the data is a URL, it retrieves the data from the URL
        and writes it to a temporary file. If the data is a string that is not a URL, it treats
        the string as a filename. If the data is bytes, it writes the bytes to a temporary file.

        :param data: The input data. This can be a URL, a filename, or bytes.
        :type data: bytes | str
        :param prefix: The prefix for the temporary file, if one is created. If None, no prefix is used.
        :type prefix: Optional[str], optional
        """
        self.__file_data = data
        self.prefix = prefix
        self._info: FFProbeInfo | None = None

    async def __aenter__(self):
        if isinstance(self.__file_data, str):
            if URL_MATCH.match(self.__file_data):
                self.filename = TemporaryFile(prefix=self.prefix, touch=False).__enter__()
                data = await get_bytes_from_name_or_url_async(self.__file_data)
                await asyncio.to_thread(_write_bytes, self.filename.path, data)
            else:
                self.filename = self.__file_data
        else:
            self.filename = TemporaryFile(prefix=self.prefix, touch=False).__enter__()
            await asyncio.to_thread(_write_bytes, self.filename.path, self.__file_data)
        return self

    async def __aexit__(self, *args, **kwargs):
        if not isinstance(self.filename, str):
            self.filename.__exit__(None, None, None)

    @property
    def filepath(self):
        if isinstance(self.filename, str):
            return self.filename
        return self.filename.path.__str__()

    async def cv_to_webp(
        self,
        animated: bool = True,
        enforce_not_broken: bool = False,
        animated_gif: bool = False,
        max_sticker_size: int = 0,
        is_webm=False,
        quality=75,
        compression_level=4,
    ) -> bytes:
        """
        This function converts a given file to webp format using ffmpeg.
        If the animated flag is set to True, it will only convert the first 6 seconds of the file.

        :param animated: If True, only the first 6 seconds of the file will be converted, defaults to True
        :type animated: bool, optional
        :param enforce_not_broken: Enforce non-broken stickers by constraining sticker size to WA limits, defaults to False
        :type enforce_not_broken: bool, optional
        :return: The converted file in bytes
        :rtype: bytes
        """
        MAX_STICKER_FILESIZE = max_sticker_size or 512000
        temp = tempfile.gettempdir() + "/" + uuid.uuid4().__str__() + ".webp"
        duration = int((await self.extract_info()).format.duration or 0)
        if not duration:
            duration = 1
        if duration > 6 and animated:
            duration = 6
        elif duration < 6:
            animated = False
        ffmpeg_command = ["ffmpeg"]
        if is_webm:
            decoder = "-c:v libvpx"
            codec = (await self.extract_info()).streams[0].codec_name
            if codec == "vp9":
                decoder += "-vp9"
            ffmpeg_command.extend(decoder.split())
        ffmpeg_command.extend(
            [
                "-i",
                self.filepath,
            ]
        )
        if animated:
            ffmpeg_command.extend(
                [
                    "-ss",
                    "00:00:00.0",
                    "-t",
                    "00:00:06.0",
                ]
            )
        ffmpeg_command.extend(
            [
                "-vcodec",
                "libwebp_anim" if animated_gif else "libwebp",
                "-vf",
                (
                    "scale='if(gt(iw,ih),512,-1)':'if(gt(iw,ih),-1,512)',fps=15, "
                    "pad=512:512:-1:-1:color=white@0.0, split [a][b]; [a] "
                    "palettegen=reserve_transparent=on:transparency_color=ffffff [p]; [b][p] paletteuse"
                ),
            ]
        )
        if enforce_not_broken:
            bitrate = f"{MAX_STICKER_FILESIZE // duration}k"
            ffmpeg_command.extend(
                [
                    "-loop",
                    "0",
                    "-preset",
                    "picture",
                    "-fs",
                    f"{MAX_STICKER_FILESIZE}",
                    "-b:v",
                    bitrate,
                    "-q:v",
                    str(quality),
                    "-compression_level",
                    str(compression_level),
                ]
            )
        ffmpeg_command.append(temp)
        await self.call(ffmpeg_command)
        return await asyncio.to_thread(_read_and_remove, temp)

    async def call(self, cmd: list[str]):
        popen = await asyncio.create_subprocess_exec(
            *cmd,
            stderr=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
        stdout, stderr = await popen.communicate()
        if popen.returncode != 0:
            raise RuntimeError(f"stderr: {stderr} Return code: {popen.returncode}")
        return stdout

    async def gif_to_mp4(self) -> bytes:
        """
        This function convertes a gif to mp4 format.
        """
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp4")
        await self.call(
            [
                "ffmpeg",
                "-i",
                self.filepath,
                "-movflags",
                "faststart",
                "-pix_fmt",
                "yuv420p",
                "-vf",
                "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-crf",
                "17",
                temp,
            ]
        )
        return await asyncio.to_thread(_read_and_remove, temp)

    async def to_mp4_copy(self) -> bytes:
        """Remuxes video to MP4 container using stream copy and faststart (no re-encoding)."""
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp4")
        await self.call(
            [
                "ffmpeg",
                "-fflags",
                "+genpts+igndts",
                "-err_detect",
                "ignore_err",
                "-max_error_rate",
                "1.0",
                "-i",
                self.filepath,
                "-map",
                "0:v",
                "-map",
                "0:a?",
                "-c:v",
                "copy",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                temp,
                "-y",
            ]
        )
        return await asyncio.to_thread(_read_and_remove, temp)

    async def to_mp4_reencode(self) -> bytes:
        """Converts/re-encodes video to H.264 with AAC copy and faststart."""
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp4")
        await self.call(
            [
                "ffmpeg",
                "-fflags",
                "+genpts+igndts",
                "-err_detect",
                "ignore_err",
                "-max_error_rate",
                "1.0",
                "-i",
                self.filepath,
                "-map",
                "0:v",
                "-map",
                "0:a?",
                "-c:v",
                "libx264",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                temp,
                "-y",
            ]
        )
        return await asyncio.to_thread(_read_and_remove, temp)

    async def to_mp3(self) -> bytes:
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp3")
        await self.call(
            [
                "ffmpeg",
                "-i",
                self.filepath,
                "-vn",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-b:a",
                "192k",
                temp,
            ]
        )
        return await asyncio.to_thread(_read_and_remove, temp)

    async def to_opus(self) -> bytes:
        """Convert audio to OGG Opus (48kHz mono) suitable for WhatsApp voice notes (PTT)."""
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.ogg")
        try:
            await self.call(_opus_cmd(self.filepath, temp))
            return await asyncio.to_thread(_read_and_remove, temp)
        except BaseException:
            if os.path.exists(temp):
                os.remove(temp)
            raise

    async def extract_waveform(self, bars: int = 64) -> bytes:
        """Extract a 64-byte normalized amplitude waveform for WhatsApp voice notes."""
        pcm = await self.call(_waveform_cmd(self.filepath))
        return _compute_waveform(pcm, bars=bars)

    async def extract_thumbnail(
        self,
        format: ImageFormat = ImageFormat.JPG,
        size: tuple[int, int] | int | None = 200,
    ) -> bytes:
        """
        Extracts a thumbnail from a video file.

        :param format: The format of the output thumbnail, defaults to ImageFormat.JPG
        :type format: ImageFormat, optional
        :param size: The size of the output thumbnail. If an integer is provided, the thumbnail will be scaled
                     while maintaining the aspect ratio. If a tuple of two integers is provided, it will be used
                     as the exact dimensions for the thumbnail, defaults to 200
        :type size: Optional[Tuple[int, int]  |  int], optional
        :return: The bytes representing the thumbnail image.
        :rtype: bytes
        """
        extra = []
        if isinstance(size, int):
            for stream in (await self.extract_info()).streams:
                if stream.codec_type == "video":
                    extra.extend(
                        [
                            "-vf",
                            "scale='if(gt(iw,ih),%i,-1)':'if(gt(iw,ih),-1,%i)'" % (size, size),
                        ]
                    )
        elif isinstance(size, tuple):
            extra.extend(["-s", "x".join(map(str, size))])
        return await self.call(
            [
                "ffmpeg",
                "-i",
                self.filepath,
                "-vframes",
                "1",
                "-an",
                *extra,
                "-f",
                format.value,
                "-",
            ]
        )

    async def extract_info(self) -> FFProbeInfo:
        """
        Extracts media file information using ffprobe tool.

        This method uses ffprobe, a tool from the FFmpeg package, to extract
        information about a media file. It returns the information in the form of
        an FFProbeInfo object, which contains the format and streams of the media file.

        :return: An FFProbeInfo object containing the format and streams of the media file.
        :rtype: FFProbeInfo
        """
        if self._info is not None:
            return self._info
        data = json.loads(
            await self.call(
                [
                    "ffprobe",
                    "-i",
                    self.filepath,
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                ]
            )
        )
        streams: list[dict] = data["streams"]
        format: dict = data["format"]
        self._info = FFProbeInfo(
            format=Format(
                **{i: format.get(i, None) for i, _ in Format.__dataclass_fields__.items()}
            ),
            streams=[
                Stream(
                    **{
                        field: data.get(field, None)
                        for field, _ in Stream.__dataclass_fields__.items()
                    }
                )
                for data in streams
            ],
        )
        return self._info


class FFmpeg:
    def __init__(self, data: bytes | str, prefix: str | None = None) -> None:
        """
        Initializes the FFmpeg class. If the data is a URL, it retrieves the data from the URL
        and writes it to a temporary file. If the data is a string that is not a URL, it treats
        the string as a filename. If the data is bytes, it writes the bytes to a temporary file.

        :param data: The input data. This can be a URL, a filename, or bytes.
        :type data: bytes | str
        :param prefix: The prefix for the temporary file, if one is created. If None, no prefix is used.
        :type prefix: Optional[str], optional
        """
        self._info: FFProbeInfo | None = None
        if isinstance(data, str):
            if URL_MATCH.match(data):
                self.filename = TemporaryFile(prefix=prefix, touch=False).__enter__()
                with open(self.filename.path, "wb") as file:
                    file.write(get_bytes_from_name_or_url(data))
            else:
                self.filename = data
        else:
            self.filename = TemporaryFile(prefix=prefix, touch=False).__enter__()
            with open(self.filename.path, "wb") as file:
                file.write(data)

    def __enter__(self):
        return self

    def __exit__(self, *ex):
        if not isinstance(self.filename, str):
            self.filename.__exit__(None, None, None)

    @property
    def filepath(self):
        if isinstance(self.filename, str):
            return self.filename
        return self.filename.path.__str__()

    def cv_to_webp(
        self,
        animated: bool = True,
        enforce_not_broken: bool = False,
        animated_gif: bool = False,
        max_sticker_size: int = 0,
        is_webm=False,
        quality=75,
        compression_level=4,
    ) -> bytes:
        """
        This function converts a given file to webp format using ffmpeg.
        If the animated flag is set to True, it will only convert the first 6 seconds of the file.

        :param animated: If True, only the first 6 seconds of the file will be converted, defaults to True
        :type animated: bool, optional
        :param enforce_not_broken: Enforce non-broken stickers by constraining sticker size to WA limits, defaults to False
        :type enforce_not_broken: bool, optional
        :return: The converted file in bytes
        :rtype: bytes
        """
        MAX_STICKER_FILESIZE = max_sticker_size or 512000
        temp = tempfile.gettempdir() + "/" + uuid.uuid4().__str__() + ".webp"
        duration = int((self.extract_info()).format.duration or 0)
        if not duration:
            duration = 1
        if duration > 6 and animated:
            duration = 6
        elif duration < 6:
            animated = False
        ffmpeg_command = ["ffmpeg"]
        if is_webm:
            decoder = "-c:v libvpx"
            codec = (self.extract_info()).streams[0].codec_name
            if codec == "vp9":
                decoder += "-vp9"
            ffmpeg_command.extend(decoder.split())
        ffmpeg_command.extend(
            [
                "-i",
                self.filepath,
            ]
        )
        if animated:
            ffmpeg_command.extend(
                [
                    "-ss",
                    "00:00:00.0",
                    "-t",
                    "00:00:06.0",
                ]
            )
        ffmpeg_command.extend(
            [
                "-vcodec",
                "libwebp_anim" if animated_gif else "libwebp",
                "-vf",
                (
                    "scale='if(gt(iw,ih),512,-1)':'if(gt(iw,ih),-1,512)',fps=15, "
                    "pad=512:512:-1:-1:color=white@0.0, split [a][b]; [a] "
                    "palettegen=reserve_transparent=on:transparency_color=ffffff [p]; [b][p] paletteuse"
                ),
            ]
        )
        if enforce_not_broken:
            bitrate = f"{MAX_STICKER_FILESIZE // duration}k"
            ffmpeg_command.extend(
                [
                    "-loop",
                    "0",
                    "-preset",
                    "picture",
                    "-fs",
                    f"{MAX_STICKER_FILESIZE}",
                    "-b:v",
                    bitrate,
                    "-q:v",
                    str(quality),
                    "-compression_level",
                    str(compression_level),
                ]
            )
        ffmpeg_command.append(temp)
        self.call(ffmpeg_command)
        return _read_and_remove(temp)

    def call(self, cmd: list[str]):
        completed = subprocess.run(
            cmd,
            stderr=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"stderr: {completed.stderr.decode(errors='replace')} Return code: {completed.returncode}"
            )
        return completed.stdout

    def gif_to_mp4(self) -> bytes:
        """
        This function convertes a gif to mp4 format.
        """
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp4")
        self.call(
            [
                "ffmpeg",
                "-i",
                self.filepath,
                "-movflags",
                "faststart",
                "-pix_fmt",
                "yuv420p",
                "-vf",
                "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-crf",
                "17",
                temp,
            ]
        )
        return _read_and_remove(temp)

    def to_mp4_copy(self) -> bytes:
        """Remuxes video to MP4 container using stream copy and faststart (no re-encoding)."""
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp4")
        self.call(
            [
                "ffmpeg",
                "-fflags",
                "+genpts+igndts",
                "-err_detect",
                "ignore_err",
                "-max_error_rate",
                "1.0",
                "-i",
                self.filepath,
                "-map",
                "0:v",
                "-map",
                "0:a?",
                "-c:v",
                "copy",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                temp,
                "-y",
            ]
        )
        try:
            with open(temp, "rb") as file:
                buf = file.read()
        finally:
            if os.path.exists(temp):
                os.remove(temp)
        return buf

    def to_mp4_reencode(self) -> bytes:
        """Converts/re-encodes video to H.264 with AAC copy and faststart."""
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp4")
        self.call(
            [
                "ffmpeg",
                "-fflags",
                "+genpts+igndts",
                "-err_detect",
                "ignore_err",
                "-max_error_rate",
                "1.0",
                "-i",
                self.filepath,
                "-map",
                "0:v",
                "-map",
                "0:a?",
                "-c:v",
                "libx264",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                temp,
                "-y",
            ]
        )
        try:
            with open(temp, "rb") as file:
                buf = file.read()
        finally:
            if os.path.exists(temp):
                os.remove(temp)
        return buf

    def to_mp3(self) -> bytes:
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp3")
        self.call(
            [
                "ffmpeg",
                "-i",
                self.filepath,
                "-vn",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-b:a",
                "192k",
                temp,
            ]
        )
        return _read_and_remove(temp)

    def to_opus(self) -> bytes:
        """Convert audio to OGG Opus (48kHz mono) suitable for WhatsApp voice notes (PTT)."""
        temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.ogg")
        try:
            self.call(_opus_cmd(self.filepath, temp))
            return _read_and_remove(temp)
        except BaseException:
            if os.path.exists(temp):
                os.remove(temp)
            raise

    def extract_waveform(self, bars: int = 64) -> bytes:
        """Extract a 64-byte normalized amplitude waveform for WhatsApp voice notes."""
        pcm = self.call(_waveform_cmd(self.filepath))
        return _compute_waveform(pcm, bars=bars)

    def extract_thumbnail(
        self,
        format: ImageFormat = ImageFormat.JPG,
        size: tuple[int, int] | int | None = 200,
    ) -> bytes:
        """
        Extracts a thumbnail from a video file.

        :param format: The format of the output thumbnail, defaults to ImageFormat.JPG
        :type format: ImageFormat, optional
        :param size: The size of the output thumbnail. If an integer is provided, the thumbnail will be scaled
                     while maintaining the aspect ratio. If a tuple of two integers is provided, it will be used
                     as the exact dimensions for the thumbnail, defaults to 200
        :type size: Optional[Tuple[int, int]  |  int], optional
        :return: The bytes representing the thumbnail image.
        :rtype: bytes
        """
        extra = []
        if isinstance(size, int):
            for stream in self.extract_info().streams:
                if stream.codec_type == "video":
                    extra.extend(
                        [
                            "-vf",
                            "scale='if(gt(iw,ih),%i,-1)':'if(gt(iw,ih),-1,%i)'" % (size, size),
                        ]
                    )
        elif isinstance(size, tuple):
            extra.extend(["-s", "x".join(map(str, size))])
        return self.call(
            [
                "ffmpeg",
                "-i",
                self.filepath,
                "-vframes",
                "1",
                "-an",
                *extra,
                "-f",
                format.value,
                "-",
            ]
        )

    def extract_info(self) -> FFProbeInfo:
        """
        Extracts media file information using ffprobe tool.

        This method uses ffprobe, a tool from the FFmpeg package, to extract
        information about a media file. It returns the information in the form of
        an FFProbeInfo object, which contains the format and streams of the media file.

        :return: An FFProbeInfo object containing the format and streams of the media file.
        :rtype: FFProbeInfo
        """
        if self._info is not None:
            return self._info
        data = json.loads(
            self.call(
                [
                    "ffprobe",
                    "-i",
                    self.filepath,
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                ]
            )
        )
        streams: list[dict] = data["streams"]
        format: dict = data["format"]
        self._info = FFProbeInfo(
            format=Format(
                **{i: format.get(i, None) for i, _ in Format.__dataclass_fields__.items()}
            ),
            streams=[
                Stream(
                    **{
                        field: data.get(field, None)
                        for field, _ in Stream.__dataclass_fields__.items()
                    }
                )
                for data in streams
            ],
        )
        return self._info
