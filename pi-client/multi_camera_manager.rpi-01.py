#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# """MultiCameraManager — Free-run architecture met timestamp-based sync (v3.0.0)"""
import os
import select
import threading
import time
import zlib
from collections import deque
from dataclasses import dataclass, replace
from typing import Optional, Tuple, Dict, Any, List, Callable, Sequence
import numpy as np
import cv2
import logging

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("MultiCameraManager")


# ---------------------------------------------------------------------------
# Data-klassen
# ---------------------------------------------------------------------------

@dataclass
class TimestampedFrame:
    frame_data: np.ndarray
    timestamp: float  # wall-clock (time.time()), gecorrigeerd per camera
    camera_id: str
    frame_number: int
    # Earliest moment the exposure can have happened, when that differs from
    # `timestamp` (RPi: minus exposure time, OpenMV: trigger, ESP32: previous frame).
    capture_start: Optional[float] = None
    exposure_us: Optional[float] = None  # RPi only (from libcamera metadata)
    # RPi only: BGR image from the low-resolution livestream stream (None unless requested).
    live_data: Optional[np.ndarray] = None

    @property
    def start_ts(self) -> float:
        return self.capture_start if self.capture_start is not None else self.timestamp


@dataclass
class SyncedTriple:
    rpi_frame: Optional[TimestampedFrame]
    openmv_frame: Optional[TimestampedFrame]
    esp32_frame: Optional[TimestampedFrame]
    sync_timestamp: float
    max_time_diff: float  # ms — verschil tussen vroegste en laatste frame

    def is_valid(self) -> bool:
        return (self.rpi_frame is not None
                and self.openmv_frame is not None
                and self.esp32_frame is not None)

    def active_frames(self) -> List[TimestampedFrame]:
        return [f for f in (self.rpi_frame, self.openmv_frame, self.esp32_frame) if f]


# ---------------------------------------------------------------------------
# RingBuffer  (thread-safe, maxlen voor automatische cleanup)
# ---------------------------------------------------------------------------

class RingBuffer:
    """Thread-safe ring buffer met verbeterde timestamp-matching."""

    def __init__(self, capacity: int = 10, on_put: Optional[Callable[[], None]] = None):
        self.buffer = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._on_put = on_put

    def put(self, item: TimestampedFrame) -> None:
        with self._lock:
            self.buffer.append(item)
        if self._on_put is not None:
            self._on_put()      # wake waiters (outside the ring lock)

    def get_latest(self) -> Optional[TimestampedFrame]:
        with self._lock:
            return self.buffer[-1] if self.buffer else None

    def get_by_timestamp(self, target_time: float,
                         tolerance_ms: float) -> Optional[TimestampedFrame]:
        """
        Geeft het frame terug dat het dichtst bij target_time ligt en binnen
        tolerance_ms valt. Zoekt de volledige buffer, niet alleen het laatste frame.
        """
        tolerance_sec = tolerance_ms / 1000.0
        with self._lock:
            if not self.buffer:
                return None
            # Zoek frame met minimale timestamp-difference binnen tolerantie
            best = min(self.buffer, key=lambda f: abs(f.timestamp - target_time))
            if abs(best.timestamp - target_time) <= tolerance_sec:
                return best
            return None

    def get_first_after(self, t_ref: float) -> Optional[TimestampedFrame]:
        """Earliest frame whose exposure started at/after t_ref, or None."""
        with self._lock:
            for f in self.buffer:
                if f.start_ts >= t_ref:
                    return f
            return None

    def size(self) -> int:
        with self._lock:
            return len(self.buffer)


# ---------------------------------------------------------------------------
# FrameCodec
# ---------------------------------------------------------------------------

class FrameCodec:
    """Snelle compressie/decompressie voor video & thermische data."""

    # PNG is lossless at every level; only speed/size change (config: encoding.png_compression).
    # Level 1 + RLE strategy: measured on rpi-17/18 (3280x2464) 1.4 s and ~5% smaller files
    # vs 2.6-2.9 s for the old level 3. Still lossless: same pixels.
    PNG_COMPRESSION = 1

    @staticmethod
    def compress_rgb_gray(frame: np.ndarray,
                          method: str = 'jpeg',
                          quality: int = 75) -> bytes:
        if frame is None or frame.size == 0:
            return b''
        arr = np.ascontiguousarray(frame)
        if arr.dtype != np.uint8:
            arr = arr.astype(np.uint8)
        if method.lower() == 'jpeg':
            params = [cv2.IMWRITE_JPEG_QUALITY, quality]
            _, buf = cv2.imencode('.jpg', arr, params)
        else:
            params = [cv2.IMWRITE_PNG_COMPRESSION, 3]
            _, buf = cv2.imencode('.png', arr, params)
        return buf.tobytes()

    @staticmethod
    def compress_thermal(frame: np.ndarray) -> bytes:
        """Verliesvrije compressie voor float32 thermische data (ESP32 en OpenMV raw)."""
        if frame is None or frame.size == 0:
            return b''
        raw = frame.astype('<f4').tobytes()
        return zlib.compress(raw, level=1)

    @staticmethod
    def compress_png_lossless(frame: np.ndarray) -> bytes:
        """Verliesvrije PNG-compressie voor uint8 beelden (RPi NOIR captatie)."""
        if frame is None or frame.size == 0:
            return b''
        arr = np.ascontiguousarray(frame)
        if arr.dtype != np.uint8:
            arr = arr.astype(np.uint8)
        params = [cv2.IMWRITE_PNG_COMPRESSION, FrameCodec.PNG_COMPRESSION,
                  cv2.IMWRITE_PNG_STRATEGY, cv2.IMWRITE_PNG_STRATEGY_RLE]
        _, buf = cv2.imencode('.png', arr, params)
        return buf.tobytes()

    @staticmethod
    def resize_for_livestream(frame: np.ndarray,
                              max_height: int = 720) -> np.ndarray:
        """Downscale een frame voor livestream als het groter is dan max_height."""
        if frame is None or frame.size == 0:
            return frame
        h, w = frame.shape[:2]
        if h <= max_height:
            return frame
        scale = max_height / h
        new_w = int(w * scale)
        return cv2.resize(frame, (new_w, max_height), interpolation=cv2.INTER_LINEAR)


# ---------------------------------------------------------------------------
# RPiNOIRCamera  — met hardware SensorTimestamp voor nauwkeurige sync
# ---------------------------------------------------------------------------

class RPiNOIRCamera:
    """
    RPi NOIR camera met hardware timestamping via picamera2.
    - Gebruikt SensorTimestamp uit metadata (nauwkeuriger dan time.time())
    - Free-run: geen sleep in worker, capture zo snel mogelijk
    - ✅ NoIR WB: laadt imx219_noir.json tuning-bestand (AWB gekalibreerd voor NoIR)
      Fallback: handmatige ColourGains gecorrigeerd voor typische roze tint
    """

    # Pixels are only copied when someone needs them (pending request / livestream):
    # a full-resolution RGB copy costs ~24 MB per frame (CPU, RAM and power).
    copy_on_demand = True

    def __init__(self, camera_id: int = 0,
                 resolution: Tuple[int, int] = (1920, 1440),
                 controls: Optional[Dict[str, Any]] = None,
                 lores_size: Optional[Tuple[int, int]] = None):
        self.camera_id = camera_id
        self.resolution = resolution
        # Separate low-resolution YUV420 stream for the livestream (None = off). Its width
        # should be a multiple of 64 so no stride padding is involved.
        self.lores_size = tuple(lores_size) if lores_size else None
        self.has_lores = False
        # Extra libcamera controls from the config, e.g. a fixed exposure for static
        # measurements: {"AeEnable": false, "ExposureTime": 10000, "AnalogueGain": 2.0}
        self.controls = dict(controls or {})
        self.frame_number = 0
        self.camera = None
        self.is_running = False
        # Offset voor conversie monotonic ns → wall-clock seconds
        self._mono_to_wall: float = time.time() - time.monotonic()
        self._setup()

    def _setup(self):
        try:
            from picamera2 import Picamera2

            if self.camera:
                self.camera.stop()

            # ✅ NoIR WB: laad imx219_noir.json tuning-bestand voor correcte AWB-kalibratie.
            # Dit bestand zit standaard in /usr/share/libcamera/ipa/rpi/vc4/ op Raspberry Pi OS.
            # Fallback naar standaard tuning als het bestand niet gevonden wordt.
            try:
                tuning = Picamera2.load_tuning_file("imx219_noir.json")
                self.camera = Picamera2(camera_num=self.camera_id, tuning=tuning)
                logger.info("[OK] RPi NOIR: imx219_noir.json tuning geladen (NoIR AWB)")
                use_manual_wb = False
            except Exception as tuning_err:
                logger.warning(
                    f"[WARN] imx219_noir.json niet gevonden ({tuning_err}), "
                    f"fallback naar handmatige WB-correctie"
                )
                self.camera = Picamera2(camera_num=self.camera_id)
                use_manual_wb = True

            main_cfg = {"size": self.resolution, "format": "RGB888"}
            self.has_lores = False
            lores = self.lores_size
            # Only worth it when the full image is bigger than the livestream image.
            if lores and lores[0] <= self.resolution[0] and lores[1] < self.resolution[1]:
                try:
                    self.camera.configure(self.camera.create_video_configuration(
                        main=main_cfg, lores={"size": lores, "format": "YUV420"}))
                    self.has_lores = True
                except Exception as lores_err:
                    logger.warning(f"[WARN] RPi lores-stream {lores} niet beschikbaar ({lores_err}) - "
                                   f"livestream gebruikt het volle beeld")
            if not self.has_lores:
                self.camera.configure(self.camera.create_video_configuration(main=main_cfg))
            self.camera.start()

            if use_manual_wb:
                # ✅ Fallback WB: rood dempen (0.9), blauw versterken (2.2)
                # Oorspronkelijke waarden (1.5, 2.5) gaven een roze tint door te hoog rood.
                # ColourGains = (red_gain, blue_gain)
                self.camera.set_controls({
                    "AwbEnable": False,
                    "ColourGains": (0.9, 2.2)
                })
                logger.info("[OK] RPi NOIR: handmatige WB-correctie actief (R=0.9, B=2.2)")
            else:
                # Met tuning-bestand: AWB aanzetten zodat de NoIR-kalibratie werkt
                self.camera.set_controls({
                    "AwbEnable": True
                })

            if self.controls:
                # JSON has no tuples; libcamera wants e.g. FrameDurationLimits as a tuple.
                ctrl = {k: tuple(v) if isinstance(v, list) else v for k, v in self.controls.items()}
                self.camera.set_controls(ctrl)
                logger.info(f"[OK] RPi NOIR: vaste controls uit config: {ctrl}")

            # Herbereken offset na (her)start zodat hij actueel blijft
            self._mono_to_wall = time.time() - time.monotonic()
            self.is_running = True
            logger.info(f"[OK] RPi NOIR activated at {self.resolution}"
                        f"{f' + lores {self.lores_size}' if self.has_lores else ''}")
        except Exception as e:
            logger.error(f"[FAIL] RPi setup error: {e}")
            self.is_running = False

    def read_frame(self, copy_pixels: bool = True,
                   copy_lores: bool = False) -> Optional[TimestampedFrame]:
        """copy_pixels=False keeps the pipeline running (timestamps, status) without
        the expensive pixel copy; such frames carry frame_data=None.
        copy_lores=True additionally returns the small livestream image in live_data."""
        if not self.is_running:
            return None
        try:
            request = self.camera.capture_request()
            live_data = None
            try:
                frame_data = request.make_array("main") if copy_pixels else None
                if copy_lores and self.has_lores:
                    try:
                        yuv = request.make_array("lores")
                        live_data = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)
                        if live_data.shape[1] != self.lores_size[0]:
                            live_data = live_data[:, :self.lores_size[0]]   # stride padding
                    except Exception as lores_err:
                        logger.warning(f"[WARN] RPi lores lezen mislukt ({lores_err}) - uitgeschakeld")
                        self.has_lores = False
                md = request.get_metadata()
            finally:
                request.release()
            sensor_ts_ns = md.get('SensorTimestamp')
            exposure_us = md.get('ExposureTime')

            # SensorTimestamp = nanoseconden monotonic sinds boot (hardware klok),
            # gekoppeld aan de start van het frame op de sensor.
            if sensor_ts_ns is not None:
                # Converteer naar wall-clock seconds
                # Offset per frame vers bepalen: een NTP-sprong na het opstarten (Pi heeft
                # geen RTC) zou anders alle RPi-timestamps t.o.v. time.time() laten achterlopen.
                ts = (sensor_ts_ns / 1e9) + (time.time() - time.monotonic())
            else:
                ts = time.time()

            # Conservative start of exposure: whatever SensorTimestamp marks exactly, the
            # exposure cannot have begun earlier than ExposureTime before it.
            start = ts - exposure_us / 1e6 if exposure_us else None

            self.frame_number += 1
            return TimestampedFrame(frame_data, ts, "RPi_NOIR_V2", self.frame_number,
                                    capture_start=start, exposure_us=exposure_us,
                                    live_data=live_data)
        except Exception as e:
            logger.error(f"[RESET] RPi camera frozen: {e}")
            self._setup()
            return None

    def stop(self):
        if self.camera:
            self.camera.stop()
        self.is_running = False


# ---------------------------------------------------------------------------
# OpenMVCamera  — free-run met timestamp-correctie
# ---------------------------------------------------------------------------

class OpenMVCamera:
    # """
    # OpenMV Lepton camera met ondersteuning voor twee modi:
    #   - raw_radiometric=False: uint8 grayscale beeld (19200 bytes)
    #   - raw_radiometric=True:  float32 temperatuurwaarden (38400 bytes)
    #
    # Free-run architectuur: geen trigger/wait, gewoon continu lezen.
    # Timestamp = midden van seriële overdracht (beste schatting van capture-moment).
    # """
    _RAW_BYTES_PER_PIXEL = 2
    _U8_BYTES_PER_PIXEL = 1
    # Only snap while someone needs a frame (pending request): the OpenMV is not part of
    # the livestream, so continuous snapping is pure USB/CPU load.
    trigger_on_demand = True

    def __init__(self, target_vid_pid: Tuple[int, int] = (0x37c5, 0x124a),
                 baud_rate: int = 115200,
                 raw_radiometric: bool = False):  # ✅ Default naar uint8 (werkt met huidige firmware)
        self.vid, self.pid = target_vid_pid
        self.baud_rate = baud_rate
        self.raw_radiometric = raw_radiometric
        self.ser = None
        self.is_running = False
        self.frame_number = 0
        self.img_width, self.img_height = 160, 120
        # Diagnostics of the last snap: trigger -> first byte, first -> last byte (ms)
        self.last_latency_ms: Optional[float] = None
        self.last_transfer_ms: Optional[float] = None

        # Bepaal verwachte data-grootte & timeout
        self.IMAGE_SIZE_BYTES = (
            self.img_width * self.img_height * self._RAW_BYTES_PER_PIXEL
            if self.raw_radiometric else self.img_width * self.img_height
        )
        bits_per_byte = 10
        # ✅ Timeout = transfer-tijd * 1.5 buffer + minimum 3s voor betrouwbaarheid
        self.serial_timeout = max(3.0, (self.IMAGE_SIZE_BYTES * bits_per_byte) / self.baud_rate * 1.5)

        self._connect()
        logger.info(
            f"[OK] OpenMV modus: {'raw radiometrisch (float32)' if self.raw_radiometric else 'uint8 grayscale'} | "
            f"timeout: {self.serial_timeout:.1f}s | expected: {self.IMAGE_SIZE_BYTES}B"
        )

    def _find_port(self) -> Optional[str]:
        import serial.tools.list_ports
        for port in serial.tools.list_ports.comports():
            if port.vid == self.vid and port.pid == self.pid:
                return port.device
        return None

    def _connect(self):
        import serial
        try:
            if self.ser:
                self.ser.close()
            port = self._find_port()
            if port:
                self.ser = serial.Serial(port, self.baud_rate,
                                         timeout=self.serial_timeout, dsrdtr=False)
                self.is_running = True
                logger.info(f"[OK] OpenMV connected on {port}")
            else:
                self.is_running = False
        except Exception as e:
            logger.error(f"[FAIL] OpenMV connection error: {e}")
            self.is_running = False

    def read_frame(self) -> Optional[TimestampedFrame]:
        # """
        # Free-run read: trigger + read in één blok, met timestamp-correctie.
        # Timestamp = midden van overdracht = beste schatting van belichtingsmoment.
        # """
        if not self.is_running or not self.ser:
            return None
        try:
            self.ser.reset_input_buffer()
            trigger_ts = time.time()
            self.ser.write(b"snap")
            self.ser.flush()

            # First byte separately: the image was certainly exposed between the trigger
            # and the moment the camera started sending it.
            first = self.ser.read(1)
            first_ts = time.time()
            img_data = first + self.ser.read(self.IMAGE_SIZE_BYTES - 1) if first else b''
            read_done_ts = time.time()

            if len(img_data) != self.IMAGE_SIZE_BYTES:
                logger.warning(
                    f"[RESET] OpenMV timeout ({len(img_data)}/{self.IMAGE_SIZE_BYTES} bytes). "
                    f"Reconnecting..."
                )
                self._connect()
                return None

            self.last_latency_ms = (first_ts - trigger_ts) * 1000
            self.last_transfer_ms = (read_done_ts - first_ts) * 1000
            # Best estimate of the exposure: halfway between trigger and first byte
            # (the old mid-transfer estimate was off by half the transfer time).
            corrected_ts = trigger_ts + (first_ts - trigger_ts) / 2.0

            if self.raw_radiometric:
                raw_vals = np.frombuffer(img_data, dtype='<H').astype(np.float32)
                frame = (raw_vals / 100.0).reshape((self.img_height, self.img_width))
            else:
                frame = np.frombuffer(img_data, dtype=np.uint8).reshape(
                    (self.img_height, self.img_width)
                )

            self.frame_number += 1
            return TimestampedFrame(frame, corrected_ts, "OpenMV_Lepton", self.frame_number,
                                      capture_start=trigger_ts)
        except Exception as e:
            logger.error(f"[ERROR] OpenMV read failed: {e}")
            self._connect()
            return None

    def stop(self):
        if self.ser:
            self.ser.close()
        self.is_running = False


# ---------------------------------------------------------------------------
# ESP32Camera  — free-run stream reader
# ---------------------------------------------------------------------------

class _Esp32Diag:
    """Light-weight stream statistics for the ESP32 reader.

    Counters are written by the reader thread(s) and read/reset by print_status();
    a torn read can only make one window's numbers slightly off, never break the stream.
    Interval statistics use the frame arrival times (the same `ts` the frames carry)."""

    N = 512  # intervals kept per window

    def __init__(self):
        self._iv = np.zeros(self.N, dtype=np.float64)
        self._last_ts: Optional[float] = None
        self.reset_window()

    def reset_window(self) -> None:
        self._n = 0
        self.t0 = time.monotonic()
        self.reads = 0
        self.bytes = 0
        self.frames = 0
        self.parse_s = 0.0
        self.parse_max_s = 0.0

    def on_read(self, nbytes: int) -> None:
        self.reads += 1
        self.bytes += nbytes

    def on_parse(self, dt: float) -> None:
        self.parse_s += dt
        if dt > self.parse_max_s:
            self.parse_max_s = dt

    def on_frame(self, ts: float) -> None:
        self.frames += 1
        if self._last_ts is not None:
            self._iv[self._n % self.N] = max(0.0, ts - self._last_ts)
            self._n += 1
        self._last_ts = ts

    def snapshot(self, reset: bool = True) -> Dict[str, float]:
        span = max(time.monotonic() - self.t0, 1e-6)
        n = min(self._n, self.N)
        iv = self._iv[:n].copy() if n else np.zeros(0)
        out = {
            "fps": self.frames / span,
            "frames": self.frames,
            "p50_ms": float(np.percentile(iv, 50)) * 1000 if n else 0.0,
            "p95_ms": float(np.percentile(iv, 95)) * 1000 if n else 0.0,
            "max_ms": float(iv.max()) * 1000 if n else 0.0,
            "reads": self.reads,
            "bytes_per_read": self.bytes / self.reads if self.reads else 0.0,
            "parse_ms_avg": self.parse_s / self.frames * 1000 if self.frames else 0.0,
            "parse_ms_max": self.parse_max_s * 1000,
        }
        if reset:
            self.reset_window()
        return out


class SenxorCommandBuilder:
    """Builds host->ESP32 command lines, but ONLY for a command format that has been
    established from sniffed traffic / Meridian documentation.

    State of knowledge: one command is known, b"#000CWREGB102DE". Its bytes after '#'
    sum to 0xDD (& 0xFF) while it carries 0xDE, and its length field says 0x0C while the
    text after it is 10 characters, so neither the checksum nor the length rule is
    established. Nothing is guessed here: FORMATS is empty on purpose. Until a format is
    registered with register(), only verbatim command lines ("raw"/"hex" entries in
    init_commands) can be sent."""

    # name -> encode(cmd: str, args: str) -> bytes
    FORMATS: Dict[str, Callable[[str, str], bytes]] = {}
    # (cmd, args, exact bytes) triples captured from the real software
    KNOWN_SAMPLES: List[Tuple[str, str, bytes]] = [("WREG", "B102", b"#000CWREGB102DE")]
    MIN_SAMPLES = 3

    @classmethod
    def register(cls, name: str, encode: Callable[[str, str], bytes],
                 sniffed: Sequence[Tuple[str, str, bytes]]) -> None:
        """Accept `encode` only if it reproduces every sniffed sample byte for byte and at
        least MIN_SAMPLES distinct samples (the known one included) were supplied."""
        samples = {(c, a): bytes(b) for c, a, b in list(cls.KNOWN_SAMPLES) + list(sniffed)}
        if len(samples) < cls.MIN_SAMPLES:
            raise ValueError(f"need >= {cls.MIN_SAMPLES} distinct sniffed samples, got {len(samples)}")
        for (c, a), expected in samples.items():
            got = encode(c, a)
            if got != expected:
                raise ValueError(f"format '{name}' does not reproduce {expected!r} (got {got!r})")
        cls.FORMATS[name] = encode

    @classmethod
    def build(cls, name: Optional[str], cmd: str, args: str) -> bytes:
        if not name or name not in cls.FORMATS:
            raise LookupError("command checksum/length format not established "
                              "(see SenxorCommandBuilder) - use a verbatim 'raw' command")
        return cls.FORMATS[name](cmd, args)


class ESP32Camera:
    # """
    # SenXor (MI48, 80x62) thermal camera on an ESP32-S3, streaming over native USB CDC.
    #
    # Frame format (firmware ESP_bin_files/senxorESP32S3 v2.24, main/usbSerialTask.c):
    #   b"   #" + 4 hex length ("2808" = 10248) + b"GFRA" + data + 4 hex checksum
    #   = 10256 bytes; image = 80x62 uint16 little-endian at byte 332..10251.
    #   Checksum = 16-bit byte sum of bytes 4..10255 *before* it is written. The
    #   firmware's memcpy (80x64 words) has just overwritten bytes 10252..10255 with 4
    #   bytes we never see, so the host can only check: sent - sum(4..10251) <= 4*255.
    #
    # The firmware only captures after the register write WREG B1=02 (continuous mode,
    # "#000CWREGB102DE"). After a sensor error or 5 failed USB transmits it sets B1=0
    # itself: the stream then stays silent until that command is sent again.
    # The stream must be read continuously: if the host stops reading for 5 s the
    # firmware counts a transmit error.
    #
    # Reader design (v2): one os.read(fd, 64 KiB) per wake-up of poll() instead of many
    # small pyserial reads, parsing with a moving offset (no re-scan from the start, no
    # per-frame copy of the 10 kB packet), and optionally a separate drain thread that
    # only reads and queues (arrival_time, bytes) so the port never falls behind.
    # """

    # Native USB ignores the baudrate; kept for UART-bridged variants of the board.
    KNOWN_BAUDS = (921600, 115200)
    START_CAPTURE_CMD = bytes.fromhex("233030304357524547423130324445")  # "#000CWREGB102DE"
    PREFIX = b"   #"
    MARKER = b"GFRA"
    IMAGE_OFFSET = 332
    # A previous frame older than this is no useful lower bound for the exposure.
    MAX_FRAME_GAP_S = 2.0
    READ_SIZE = 65536
    SILENCE_S = 2.0         # no byte for this long = stalled (watchdog, as before)
    LOOP_SLICE_S = 0.25     # read_frame never blocks longer than this without returning
    COMPACT_AT = 65536      # drop consumed bytes from the buffer once this many are dead
    DRAIN_QUEUE_MAX = 4096  # chunks; only reached when the parser thread is stuck

    _OPTION_KEYS = ("diagnostics", "drain_thread", "baud_switching", "cpu_affinity",
                    "init_commands_enabled", "init_commands", "command_format",
                    "revert_on_stop")

    def __init__(self, target_hwid_partial: str = "0416:B002",
                 baud_rate: int = 921600, *,
                 diagnostics: bool = True,
                 drain_thread: bool = False,
                 baud_switching: bool = False,
                 cpu_affinity=None,
                 init_commands: Optional[List[Any]] = None,
                 init_commands_enabled: bool = False,
                 command_format: Optional[str] = None,
                 revert_on_stop: bool = False,
                 **unknown):
        if unknown:
            logger.warning(f"[ESP32] onbekende opties genegeerd: {sorted(unknown)}")
        self.hwid = target_hwid_partial.upper()
        # Configured baud first, then the other known ones (only tried when baud_switching).
        self.baud_candidates = [baud_rate] + [b for b in self.KNOWN_BAUDS if b != baud_rate]
        self._baud_idx = 0
        self.baud_switching = bool(baud_switching)
        self.drain_thread = bool(drain_thread)
        self.init_commands = list(init_commands or [])
        self.init_commands_enabled = bool(init_commands_enabled)
        self.command_format = command_format
        self.revert_on_stop = bool(revert_on_stop)
        if cpu_affinity is None:
            self._cpu_set = None
        elif isinstance(cpu_affinity, int):
            self._cpu_set = {cpu_affinity}
        else:
            self._cpu_set = {int(c) for c in cpu_affinity} or None
        self._pinned_tid = None
        self.ser = None
        self._fd: Optional[int] = None
        self._poll = None
        self.is_running = False
        self.buffer = bytearray()
        self._rd = 0      # start of the unconsumed bytes in `buffer`
        self._scan = 0    # where the next search for MARKER starts (never before _rd)
        self._need = 0    # >0: a validated header sits at _rd, this is the packet length
        self.frame_number = 0
        self.img_width, self.img_height = 80, 62
        self.IMAGE_SIZE_BYTES = self.img_width * self.img_height * 2
        # Diagnostics (shown in the STATUS line)
        self.connects = 0       # connection attempts
        self.empty_reads = 0    # 2 s periods without any byte
        self.bad_frames = 0     # frames with a wrong checksum
        self.resyncs = 0        # times bytes had to be skipped to find a frame start
        self.restarts = 0       # capture restarted with WREG B1=02 after a stall
        self.dup_frames = 0     # first frame after a restart identical to the previous one
        self.drain_overflows = 0
        self._diag = _Esp32Diag() if diagnostics else None
        self._empty_streak = 0
        self._bad_streak = 0
        self._last_rx_mono = time.monotonic()
        self._last_chunk_ts = time.time()      # arrival time of the newest bytes
        self._frame_ts: Optional[float] = None  # arrival of the current frame's header
        self._prev_frame_ts: Optional[float] = None
        self._post_restart = False
        self._last_crc: Optional[int] = None
        self._warned_cmd_format = False
        # drain-thread plumbing
        self._chunks: deque = deque()
        self._chunk_evt = threading.Event()
        self._drain_thr: Optional[threading.Thread] = None
        self._drain_stop = threading.Event()
        self._drain_error: Optional[BaseException] = None
        self._ack_token: Optional[bytes] = None
        self._ack_evt = threading.Event()
        self._connect()

    # -----------------------------------------------------------------------
    # Connection
    # -----------------------------------------------------------------------

    @property
    def baud_rate(self) -> int:
        return self.baud_candidates[self._baud_idx]

    def _next_baud(self, reason: str):
        """Switch to the next candidate baudrate (the next _connect() will use it).
        Pointless for native USB CDC, so only when baud_switching is enabled."""
        old = self.baud_rate
        if not self.baud_switching or len(self.baud_candidates) < 2:
            logger.warning(f"[ESP32] {reason} - opnieuw verbinden @ {old} baud (baud-wissel uit)")
            return
        self._baud_idx = (self._baud_idx + 1) % len(self.baud_candidates)
        logger.warning(f"[ESP32] {reason} - baudrate {old} -> {self.baud_rate}")

    def _reset_stream_state(self) -> None:
        """Forget everything that is buffered: a half packet from before a restart or
        reconnect can never be completed."""
        self.buffer = bytearray()
        self._rd = self._scan = self._need = 0
        self._frame_ts = None
        self._chunks.clear()
        self._chunk_evt.clear()

    def _connect(self):
        import serial
        import serial.tools.list_ports
        self.connects += 1
        try:
            self._stop_drain()
            if self.ser:
                self.ser.close()
            port = next(
                (p.device for p in serial.tools.list_ports.comports()
                 if self.hwid in p.hwid.upper()),
                None
            )
            if port:
                self.ser = serial.Serial(port, self.baud_rate, timeout=2.0, dsrdtr=False)
                time.sleep(0.5)
                self._reset_stream_state()
                self._prev_frame_ts = None
                self._empty_streak = 0
                self._post_restart = True
                self._last_rx_mono = time.monotonic()
                self._setup_fd()
                if self.drain_thread:
                    self.ser.reset_input_buffer()   # stale pre-connect frames would get a fresh timestamp
                    self._start_drain()
                handshake_ok = self._start_capture()
                self._last_rx_mono = time.monotonic()
                self.is_running = True
                logger.info(f"[OK] ESP32 connected on {port} @ {self.baud_rate} baud "
                            f"(handshake {'ok' if handshake_ok else 'GEEN ANTWOORD'}"
                            f"{', drain-thread' if self.drain_thread else ''})")
            else:
                logger.warning(f"[ESP32] poort met hwid '{self.hwid}' niet gevonden op USB")
                self.is_running = False
        except Exception as e:
            logger.error(f"[FAIL] ESP32 connection error: {e}")
            self.is_running = False

    def _setup_fd(self) -> None:
        """Raw fd + poll object for the fast read path (Linux). poll() instead of select()
        so a high fd number (libcamera holds many) cannot hit select's 1024 limit."""
        self._fd = self._poll = None
        if os.name == "posix" and hasattr(select, "poll"):
            try:
                self._fd = self.ser.fileno()
                self._poll = select.poll()
                self._poll.register(self._fd, select.POLLIN)
            except Exception as e:
                logger.warning(f"[ESP32] snelle leespad niet beschikbaar ({e}) - pyserial-reads")
                self._fd = self._poll = None

    # -----------------------------------------------------------------------
    # Start / init commands
    # -----------------------------------------------------------------------

    def _send_and_wait_ack(self, cmd: bytes, token: bytes = b"WREG", timeout_s: float = 0.5,
                           ack_tail: int = 5) -> Tuple[bool, bytes]:
        """Write one command and wait for a reply containing `token`.
        Returns (acknowledged, reply bytes seen (sync mode only))."""
        if self._drain_thr is not None:
            # The drain thread owns the port: it signals when it sees the token. The reply
            # bytes stay in the chunk queue; the parser skips them as junk.
            self._ack_evt.clear()
            self._ack_token = token
            self.ser.write(cmd)
            self.ser.flush()
            ok = self._ack_evt.wait(timeout_s)
            self._ack_token = None
            return ok, b""
        self.ser.write(cmd)
        self.ser.flush()
        reply = bytearray()
        deadline = time.time() + timeout_s
        while time.time() < deadline and token not in reply:
            n = self.ser.in_waiting
            if n:
                reply.extend(self.ser.read(n))
            else:
                time.sleep(0.02)
        # Acknowledgement = "   #0008WREG" + 4 checksum chars + NUL. Everything else
        # may already be frame data: keep it.
        ack = reply.find(token)
        rest = reply[ack + len(token) + ack_tail:] if ack >= 0 else reply
        if rest:
            self._last_chunk_ts = time.time()
            self._last_rx_mono = time.monotonic()
            self.buffer.extend(rest)
        return ack >= 0, bytes(reply[:48])

    def _start_capture(self) -> bool:
        """(Re)start continuous capture; True when the firmware acknowledged the write.
        Optional init_commands (config) are sent first, each one logged with its ACK."""
        self._send_init_commands()
        for _ in range(3):
            ok, _reply = self._send_and_wait_ack(self.START_CAPTURE_CMD, b"WREG")
            if ok:
                return True
        return False

    def _resolve_command(self, entry: Any) -> Optional[Tuple[bytes, bytes, str]]:
        """entry -> (bytes to send, ack token, label), or None when it cannot be built."""
        if isinstance(entry, str):
            entry = {"raw": entry}
        if not isinstance(entry, dict) or entry.get("enabled", True) is False:
            return None
        token = str(entry.get("ack", "WREG")).encode()
        if "raw" in entry:
            data, label = str(entry["raw"]).encode("ascii"), str(entry.get("label", entry["raw"]))
        elif "hex" in entry:
            data = bytes.fromhex(str(entry["hex"]))
            label = str(entry.get("label", entry["hex"]))
        elif "cmd" in entry:
            try:
                data = SenxorCommandBuilder.build(self.command_format, str(entry["cmd"]),
                                                  str(entry.get("args", "")))
            except LookupError as e:
                if not self._warned_cmd_format:
                    self._warned_cmd_format = True
                    logger.warning(f"[ESP32] init-commando {entry} overgeslagen: {e}")
                return None
            label = str(entry.get("label", f"{entry['cmd']} {entry.get('args', '')}"))
        else:
            logger.warning(f"[ESP32] init-commando zonder raw/hex/cmd overgeslagen: {entry}")
            return None
        return data, token, label

    def _send_init_commands(self) -> None:
        if not (self.init_commands_enabled and self.init_commands):
            return
        for entry in self.init_commands:
            r = self._resolve_command(entry)
            if r is None:
                continue
            data, token, label = r
            ok, reply = self._send_and_wait_ack(data, token)
            logger.info(f"[ESP32] init-commando {label!r}: {'ACK' if ok else 'GEEN ACK'}"
                        f"{' ' + repr(reply) if reply else ''}")

    def _revert_init_commands(self) -> None:
        """Send the optional 'revert' command of every init entry (reverse order)."""
        for entry in reversed(self.init_commands):
            if isinstance(entry, dict) and entry.get("revert") and entry.get("enabled", True) is not False:
                ok, reply = self._send_and_wait_ack(str(entry["revert"]).encode("ascii"),
                                                    str(entry.get("ack", "WREG")).encode())
                logger.info(f"[ESP32] revert {entry['revert']!r}: {'ACK' if ok else 'GEEN ACK'}")

    # -----------------------------------------------------------------------
    # Reading (fast path + optional drain thread)
    # -----------------------------------------------------------------------

    def _pin_current_thread(self) -> None:
        if not self._cpu_set:
            return
        try:
            os.sched_setaffinity(0, self._cpu_set)   # pid 0 = calling thread on Linux
            logger.info(f"[ESP32] lees-thread vastgepind op CPU {sorted(self._cpu_set)}")
        except (AttributeError, OSError) as e:
            logger.warning(f"[ESP32] CPU-affiniteit niet ingesteld: {e}")
            self._cpu_set = None

    def _poll_read(self, fd: int, poller, timeout_s: float) -> bytes:
        """One os.read after poll(); b'' on timeout. Raises OSError on EOF / hang-up."""
        events = poller.poll(int(timeout_s * 1000) + 1)
        if not events:
            return b""
        mask = events[0][1]
        if mask & select.POLLIN:
            try:
                data = os.read(fd, self.READ_SIZE)
            except BlockingIOError:
                return b""
            if not data:
                raise OSError("serial port returned EOF")
            return data
        raise OSError(f"serial port error/hang-up (poll mask {mask:#x})")

    def _next_chunk(self, timeout_s: float) -> Optional[Tuple[float, bytes]]:
        """(arrival time, bytes) of the next chunk, or None when nothing arrived in time."""
        if self._drain_thr is not None:
            end = time.monotonic() + timeout_s
            while True:
                try:
                    return self._chunks.popleft()
                except IndexError:
                    pass
                if self._drain_error is not None:
                    err, self._drain_error = self._drain_error, None
                    raise err
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return None
                self._chunk_evt.wait(remaining)
                self._chunk_evt.clear()
        if self._fd is not None:
            data = self._poll_read(self._fd, self._poll, timeout_s)
        else:   # no raw fd (non-Linux): plain pyserial read, blocks up to the port timeout
            data = self.ser.read(max(1, self.ser.in_waiting))
        if not data:
            return None
        now = time.time()
        if self._diag is not None:
            self._diag.on_read(len(data))
        return now, data

    def _start_drain(self) -> None:
        self._stop_drain()
        self._drain_stop = threading.Event()
        self._drain_error = None
        self._chunks.clear()
        self._chunk_evt.clear()
        t = threading.Thread(target=self._drain_loop,
                             args=(self._fd, self._poll, self._drain_stop),
                             daemon=True, name="esp32-drain")
        self._drain_thr = t
        t.start()

    def _stop_drain(self) -> None:
        t, self._drain_thr = self._drain_thr, None
        self._drain_stop.set()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)

    def _drain_loop(self, fd: Optional[int], poller, stop: threading.Event) -> None:
        """Only reads: timestamp each chunk on arrival and queue it. No parsing here."""
        self._pin_current_thread()
        tail = b""
        while not stop.is_set():
            try:
                data = self._poll_read(fd, poller, 0.25)
            except Exception as e:
                if not stop.is_set():
                    self._drain_error = e
                    self._chunk_evt.set()
                return
            if not data:
                continue
            now = time.time()
            token = self._ack_token
            if token and token in tail + data:
                self._ack_evt.set()
            tail = data[-(len(token) - 1):] if token else b""
            if self._diag is not None:
                self._diag.on_read(len(data))
            if len(self._chunks) >= self.DRAIN_QUEUE_MAX:
                self._chunks.popleft()
                self.drain_overflows += 1
            self._chunks.append((now, data))
            self._chunk_evt.set()

    def _on_silence(self) -> None:
        """No byte for SILENCE_S: same escalation as before (restart, then reconnect)."""
        self.empty_reads += 1
        self._empty_streak += 1
        self._last_rx_mono = time.monotonic()
        if self._empty_streak == 1:
            # The firmware stops capturing by itself after errors: restart it. A half
            # packet that is still buffered can never be completed, so drop it first;
            # the first frame after the restart is checked against the last delivered one.
            self.restarts += 1
            logger.warning("[ESP32] 2s geen data - opname herstarten (WREG B1=02)")
            self._reset_stream_state()
            self._post_restart = True
            self._start_capture()
            self._last_rx_mono = time.monotonic()
        elif self._empty_streak >= 3:
            self._empty_streak = 0
            self._next_baud("6s geen data")
            self._connect()

    # -----------------------------------------------------------------------
    # Parsing
    # -----------------------------------------------------------------------

    @staticmethod
    def _to_celsius(raw: np.ndarray) -> np.ndarray:
        """SenXor pixels are deci-Kelvin, or centi-Kelvin in high-resolution mode
        (register B9 bit 7; see AutoGain.c: /10 - 273 resp. /100 - 273). The two ranges do
        not overlap for -40..300 degC (2331..5731 vs 23315..57315), so the median tells."""
        scale = 100.0 if np.median(raw) > 15000 else 10.0
        return raw / scale - 273.15

    @staticmethod
    def _checksum_ok(frame) -> bool:
        """`frame` may be bytes or a memoryview (no copy)."""
        try:
            sent = int(bytes(frame[-4:]), 16)
        except ValueError:
            return False
        body = int(np.frombuffer(frame, dtype=np.uint8)[4:-4].sum(dtype=np.uint64)) & 0xFFFF
        # The firmware also summed the 4 bytes that sat in the checksum field before it
        # was written (memory just past the sensor frame): unknown, but each 0..255.
        # A shifted or corrupted frame passes this with a chance of ~1.6%.
        diff = (sent - body) & 0xFFFF
        return diff <= 4 * 255

    def _compact(self) -> None:
        """Drop consumed bytes lazily instead of `del buf[:n]` after every frame."""
        buf = self.buffer
        if self._rd >= len(buf):
            buf.clear()
            self._rd = self._scan = 0
        elif self._rd >= self.COMPACT_AT:
            del buf[:self._rd]
            self._scan = max(0, self._scan - self._rd)
            self._rd = 0

    def _parse(self) -> Optional[TimestampedFrame]:
        if self._diag is None:
            return self._extract_frame()
        t0 = time.perf_counter()
        frame = self._extract_frame()
        self._diag.on_parse(time.perf_counter() - t0)
        if frame is not None:
            self._diag.on_frame(frame.timestamp)
        return frame

    def _extract_frame(self) -> Optional[TimestampedFrame]:
        """Take one complete, checksum-verified frame out of the buffer (or None).

        State between calls: _rd (first unconsumed byte), _scan (search position, so the
        buffer is never re-scanned from the start) and _need (length of the packet whose
        header is already validated at _rd: while waiting for its body nothing is searched)."""
        buf = self.buffer
        marker, prefix = self.MARKER, self.PREFIX
        min_total = self.IMAGE_OFFSET + self.IMAGE_SIZE_BYTES + 4
        while True:
            rd = self._rd
            if not self._need:
                pos = buf.find(marker, max(self._scan, rd))
                if pos < 0:
                    # Keep a tail that may hold the beginning of the next header.
                    if len(buf) - rd > 12:
                        self._rd = rd = len(buf) - 12
                        self.resyncs += 1
                    self._scan = max(rd, len(buf) - (len(marker) - 1))
                    self._compact()
                    return None
                start = pos - 8
                if start < rd or buf[start:start + 4] != prefix:
                    self._rd = self._scan = pos + len(marker)    # "GFRA" without header: not a frame
                    self.resyncs += 1
                    self._frame_ts = None
                    continue
                if start > rd:
                    self.resyncs += 1                            # junk before the header
                    self._frame_ts = None
                self._rd = rd = start
                try:
                    total = 8 + int(bytes(buf[rd + 4:rd + 8]), 16)
                except ValueError:
                    total = 0
                if total < min_total:
                    self._rd = self._scan = rd + 4
                    self.resyncs += 1
                    self._frame_ts = None
                    continue
                self._need = total
                if self._frame_ts is None:
                    self._frame_ts = self._last_chunk_ts         # header arrived with the newest bytes
            total = self._need
            if len(buf) - rd < total:
                return None                                      # wait for the rest of the packet

            # Complete packet at buf[rd:rd+total]: verify and convert without copying it.
            mv = memoryview(buf)[rd:rd + total]
            try:
                ok = self._checksum_ok(mv)
                if ok:
                    raw_vals = np.frombuffer(mv, dtype='<u2', count=self.img_width * self.img_height,
                                             offset=self.IMAGE_OFFSET).astype(np.float32)
                    crc = zlib.crc32(mv)
            finally:
                mv.release()
            self._need = 0
            if not ok:
                # Typically a truncated frame that ran into the next header: skip only
                # this header and search again, so the next (good) frame is not lost.
                self._rd = self._scan = rd + len(prefix)
                self._frame_ts = None
                self.bad_frames += 1
                self._bad_streak += 1
                if self._bad_streak >= 5:
                    self._bad_streak = 0
                    self._next_baud("5 frames met foute checksum")
                    self._connect()
                    return None
                continue
            self._bad_streak = 0
            self._rd = self._scan = rd + total
            self._compact()
            if self._post_restart:
                # Right after a (re)start the firmware could resend the last packet:
                # never put the same frame in the ring twice.
                self._post_restart = False
                if crc == self._last_crc:
                    self.dup_frames += 1
                    self._frame_ts = None
                    continue
            self._last_crc = crc
            ts, self._frame_ts = self._frame_ts, None
            prev, self._prev_frame_ts = self._prev_frame_ts, ts

            frame_celsius = self._to_celsius(raw_vals).reshape((self.img_height, self.img_width))
            # The sensor data was read out after the previous frame had been sent; with
            # no recent previous frame fall back to a conservative bound.
            if prev is not None and ts - prev <= self.MAX_FRAME_GAP_S:
                capture_start = prev
            else:
                capture_start = ts - self.MAX_FRAME_GAP_S
            self.frame_number += 1
            return TimestampedFrame(frame_celsius, ts, "ESP32_Thermal", self.frame_number,
                                    capture_start=capture_start)

    def read_frame(self) -> Optional[TimestampedFrame]:
        """Blocks until a frame is complete (it keeps reading internally, so the worker
        loop never has to sleep between small chunks). Returns None after LOOP_SLICE_S
        without a frame (lets the worker check its stop flag), after the silence
        watchdog fired, or after an error."""
        if not self.is_running or not self.ser:
            return None
        try:
            if self._cpu_set and not self.drain_thread and self._pinned_tid != threading.get_ident():
                self._pinned_tid = threading.get_ident()
                self._pin_current_thread()
            t_end = time.monotonic() + self.LOOP_SLICE_S
            while True:
                frame = self._parse()                      # a second frame may already be buffered
                if frame is not None:
                    return frame
                now = time.monotonic()
                silence_left = self._last_rx_mono + self.SILENCE_S - now
                if silence_left <= 0:
                    self._on_silence()
                    return None
                wait = min(t_end - now, silence_left)
                if wait <= 0:
                    return None
                item = self._next_chunk(wait)
                if item is None:
                    continue
                ts, data = item
                self._empty_streak = 0
                self._last_rx_mono = time.monotonic()
                self._last_chunk_ts = ts
                self.buffer.extend(data)
        except Exception as e:
            logger.error(f"[RESET] ESP32 stream error: {e}")
            self._connect()
            return None

    # -----------------------------------------------------------------------
    # Diagnostics / stop
    # -----------------------------------------------------------------------

    def diag_line(self) -> str:
        """One-line summary of the window since the previous call (empty when disabled)."""
        if self._diag is None:
            return ""
        s = self._diag.snapshot()
        extra = f" dup={self.dup_frames}"
        if self.drain_thread:
            extra += f" drain_q={len(self._chunks)} overflow={self.drain_overflows}"
        return (f"fps={s['fps']:.1f} dt[p50/p95/max]={s['p50_ms']:.0f}/{s['p95_ms']:.0f}/{s['max_ms']:.0f}ms "
                f"B/read={s['bytes_per_read']:.0f} reads={s['reads']} "
                f"parse={s['parse_ms_avg']:.2f}ms(max {s['parse_ms_max']:.1f}){extra}")

    def stop(self):
        self._stop_drain()
        if self.revert_on_stop and self.ser:
            try:
                self._revert_init_commands()
            except Exception as e:
                logger.warning(f"[ESP32] revert mislukt: {e}")
        if self.ser:
            self.ser.close()
        self.is_running = False


# ---------------------------------------------------------------------------
# MultiCameraManager  — FREE-RUN ARCHITECTURE (v3.0.0)
# ---------------------------------------------------------------------------

class MultiCameraManager:
    # """
    # ✅ FREE-RUN ARCHITECTURE:
    # - Alle cameras draaien continu in eigen thread, geen triggers/events
    # - Elke frame krijgt timestamp bij capture
    # - Sync via software timestamp-matching (geen blocking wait)
    # - Robuust tegen seriële latency (OpenMV ~1.7s, ESP32 stream)
    #
    # Voordelen:
    # - Geen race conditions tussen trigger en seriële read
    # - Geen sync-timeout die hoofddraad blokkeert
    # - ESP32 buffer vult continu (geen wait op event)
    # - OpenMV timestamp-correctie behouden voor nauwkeurige sync
    # """

    # Max wait (s) per camera for a frame exposed after the request. OpenMV ~1.7s/frame.
    FRESH_TIMEOUT_S = {'rpi': 3.0, 'esp32': 3.0, 'openmv': 8.0}
    RECONNECT_INTERVAL_S = 5.0  # retry period for a serial camera that is not running

    def __init__(self, buffer_size: int = 10, sync_tolerance_ms: float = 3000,  # ✅ 3s default voor software matching
                 rpi_buffer_size: Optional[int] = None,
                 openmv_buffer_size: Optional[int] = None,
                 esp32_buffer_size: Optional[int] = None):
        self.buffer_size = buffer_size
        self.sync_tolerance_ms = sync_tolerance_ms

        # Wakes get_frames_after() as soon as any ring receives a frame (replaces polling).
        self._frame_cond = threading.Condition()
        self._put_seq = 0

        # Buffers — per camera configurable (an RPi frame is ~24 MB at full resolution);
        # unset = buffer_size, i.e. the old behaviour.
        self.rpi_buffer = RingBuffer(capacity=rpi_buffer_size or buffer_size, on_put=self._signal_frame)
        self.openmv_buffer = RingBuffer(capacity=openmv_buffer_size or buffer_size, on_put=self._signal_frame)
        self.esp32_buffer = RingBuffer(capacity=esp32_buffer_size or buffer_size, on_put=self._signal_frame)
        # Small livestream images (lores stream) of the RPi camera.
        self.rpi_live_buffer = RingBuffer(capacity=2)

        self.rpi_camera = None
        self.openmv_camera = None
        self.esp32_camera = None

        self.stop_event = threading.Event()
        self.threads: Dict[str, threading.Thread] = {}

        self._frame_counts = np.zeros(3, dtype=np.int64)
        self._count_idx = {'rpi': 0, 'openmv': 1, 'esp32': 2}
        self._start_time: Optional[float] = None
        self._active_keys: List[str] = []
        # Newest frame time per camera, also for frames whose pixels were not kept.
        self._last_ts: Dict[str, float] = {}
        # For the STATUS line: frame rate over the last interval instead of since start.
        self._status_prev = (time.time(), np.zeros(3, dtype=np.int64))

        # Demand per camera = number of consumers that need its frames right now (pending
        # requests, livestream). Without demand the RPi skips the pixel copy and the
        # OpenMV does not snap; the ESP32 stream is always drained (the firmware needs it).
        self._demand: Dict[str, int] = {'rpi': 0, 'openmv': 0, 'esp32': 0}
        self._demand_lock = threading.Lock()
        # Part of the RPi demand that only needs the small livestream image.
        self._demand_live = 0

        # ✅ VERWIJDERD: capture-event architecture (niet meer nodig met free-run)
        # self._capture_event = threading.Event()
        # self._capture_results: Dict[...] = {}
        # self._result_lock = threading.Lock()
        # self._triggered_keys: List[str] = []

    # -----------------------------------------------------------------------
    # Initialisatie
    # -----------------------------------------------------------------------

    def initialize_cameras(
            self,
            rpi_enabled: bool = True,
            openmv_enabled: bool = True,
            esp32_enabled: bool = True,
            openmv_raw_radiometric: bool = False,  # ✅ Default naar uint8 voor compatibiliteit
            **kwargs
    ) -> bool:
        # """
        # openmv_raw_radiometric=True  → float32 data (vereist raw uint16 firmware)
        # openmv_raw_radiometric=False → uint8 grayscale (werkt met standaard firmware)
        # """
        if rpi_enabled:
            self.rpi_camera = RPiNOIRCamera(
                resolution=kwargs.get('rpi_resolution', (1920, 1440)),
                controls=kwargs.get('rpi_controls'),
                lores_size=kwargs.get('rpi_lores_size')
            )
        if openmv_enabled:
            self.openmv_camera = OpenMVCamera(
                target_vid_pid=kwargs.get('openmv_vid_pid', (0x37c5, 0x124a)),
                raw_radiometric=openmv_raw_radiometric
            )
        if esp32_enabled:
            self.esp32_camera = ESP32Camera(
                target_hwid_partial=kwargs.get('esp32_hwid', "0416:B002"),
                baud_rate=kwargs.get('esp32_baud', 921600),
                **(kwargs.get('esp32_options') or {})
            )

        ok = sum(
            c.is_running
            for c in [self.rpi_camera, self.openmv_camera, self.esp32_camera]
            if c
        )
        logger.info(f"{ok} camera(s) active")
        return ok > 0

    # -----------------------------------------------------------------------
    # Workers — FREE-RUN: elke camera leest continu
    # -----------------------------------------------------------------------

    def _continuous_worker(self, camera, ring: RingBuffer, key: str) -> None:
        # """
        # ✅ Generieke free-run worker: leest frames continu, ongeacht camera-type.
        # Geen events, geen triggers, geen blocking — gewoon lezen en bufferen.
        # """
        idx = self._count_idx[key]
        last_retry = 0.0
        copy_on_demand = getattr(camera, 'copy_on_demand', False)
        trigger_on_demand = getattr(camera, 'trigger_on_demand', False)
        while not self.stop_event.is_set():
            if not (camera and camera.is_running):
                # Serial cameras (OpenMV/ESP32) can vanish from USB for a moment after a
                # reconnect; without a retry they would stay dead until the client restarts.
                reconnect = getattr(camera, '_connect', None)
                if reconnect and time.time() - last_retry >= self.RECONNECT_INTERVAL_S:
                    last_retry = time.time()
                    logger.info(f"[RETRY] {key}: camera niet actief - opnieuw verbinden")
                    reconnect()
                    if camera.is_running and key not in self._active_keys:
                        # Found only after start() (e.g. the ESP was resetting while the
                        # client started): from now on it takes part in sync and captures.
                        # A new list, so a thread iterating the old one is not disturbed.
                        self._active_keys = self._active_keys + [key]
                        logger.info(f"[START] {key} alsnog gevonden, nu actief: {self._active_keys}")
                time.sleep(0.1)
                continue

            demand = self.has_demand(key)
            if trigger_on_demand and not demand:
                time.sleep(0.02)
                continue

            t0 = time.monotonic()
            if copy_on_demand:
                frame = camera.read_frame(copy_pixels=self._needs_full(key),
                                          copy_lores=self._needs_live(key))
            else:
                frame = camera.read_frame()
            if frame:
                self._frame_counts[idx] += 1
                self._last_ts[key] = frame.timestamp
                if frame.frame_data is not None:
                    ring.put(frame)
                if frame.live_data is not None and key == 'rpi':
                    # Keep the livestream ring light: no 24 MB array in it.
                    self.rpi_live_buffer.put(frame if frame.frame_data is None
                                             else replace(frame, frame_data=None))
            elif time.monotonic() - t0 < 0.001:
                # Returned immediately without a frame: avoid a CPU spin. (Blocking reads
                # that just waited for data are not delayed further.)
                time.sleep(0.01)

    # -----------------------------------------------------------------------
    # Demand (who needs pixels right now)
    # -----------------------------------------------------------------------

    def demand_acquire(self, keys=None, live: bool = False) -> None:
        """Register a consumer for these cameras (default: all). live=True: the consumer
        (livestream) only needs the small lores image of the RPi camera."""
        with self._demand_lock:
            for k in keys or self._demand:
                self._demand[k] += 1
                if live and k == 'rpi':
                    self._demand_live += 1

    def demand_release(self, keys=None, live: bool = False) -> None:
        with self._demand_lock:
            for k in keys or self._demand:
                self._demand[k] = max(0, self._demand[k] - 1)
                if live and k == 'rpi':
                    self._demand_live = max(0, self._demand_live - 1)
        if not self._needs_full('rpi'):
            # Nobody needs the buffered full-resolution frames any more: free the memory.
            with self.rpi_buffer._lock:
                self.rpi_buffer.buffer.clear()
        if not self._needs_live('rpi'):
            with self.rpi_live_buffer._lock:
                self.rpi_live_buffer.buffer.clear()

    def _lores_available(self) -> bool:
        return bool(self.rpi_camera and getattr(self.rpi_camera, 'has_lores', False))

    def _needs_full(self, key: str) -> bool:
        """Full-resolution pixels wanted. Livestream demand counts as full demand only
        when the camera has no lores stream (old behaviour)."""
        with self._demand_lock:
            total = self._demand.get(key, 0)
            if key != 'rpi':
                return total > 0
            live = self._demand_live
        return total - live > 0 or (live > 0 and not self._lores_available())

    def _needs_live(self, key: str) -> bool:
        return key == 'rpi' and self._demand_live > 0 and self._lores_available()

    def _signal_frame(self) -> None:
        with self._frame_cond:
            self._put_seq += 1
            self._frame_cond.notify_all()

    def has_demand(self, key: Optional[str] = None) -> bool:
        if key is None:
            return any(self._demand.values())
        return self._demand.get(key, 0) > 0

    # -----------------------------------------------------------------------
    # Start / Stop
    # -----------------------------------------------------------------------

    def start(self) -> None:
        pairs = [
            ('rpi', self.rpi_camera, self.rpi_buffer),
            ('openmv', self.openmv_camera, self.openmv_buffer),
            ('esp32', self.esp32_camera, self.esp32_buffer),
        ]
        self._active_keys = [key for key, cam, _ in pairs if cam and cam.is_running]
        self.stop_event.clear()
        self._start_time = time.time()

        # ✅ ALLE cameras gebruiken dezelfde free-run worker
        # Also a configured camera that is not found yet (e.g. an ESP that was resetting
        # while the client started) gets a worker: the worker keeps retrying it.
        for key, cam, buf in pairs:
            if cam:
                t = threading.Thread(
                    target=self._continuous_worker,
                    args=(cam, buf, key),
                    daemon=True
                )
                self.threads[key] = t
                t.start()

        logger.info(f"[START] Free-run capture gestart voor: {self._active_keys}")

    def stop(self) -> None:
        self.stop_event.set()
        self._signal_frame()
        for t in self.threads.values():
            t.join(timeout=2.0)
        for c in [self.rpi_camera, self.openmv_camera, self.esp32_camera]:
            if c:
                c.stop()
        logger.info("[STOP] Camera threads stopped & hardware released.")

    def flush_frame_buffer(self) -> None:
        flush_time = time.time()

        for buf in (self.rpi_buffer, self.openmv_buffer, self.esp32_buffer):
            with buf._lock:
                buf.buffer.clear()

        logger.info(f"[FLUSH] Ring-buffers geleegd (actief: {self._active_keys})")

        buf_map = {
            'rpi': self.rpi_buffer,
            'openmv': self.openmv_buffer,
            'esp32': self.esp32_buffer,
        }

        deadline = time.time() + 10.0  # OpenMV kan ~1.7s per frame duren
        while time.time() < deadline:
            fresh = all(
                (buf_map[key].get_latest() is not None and
                 buf_map[key].get_latest().timestamp > flush_time)
                for key in self._active_keys
            )
            if fresh:
                logger.info("[FLUSH] Verse frames beschikbaar voor alle actieve cameras")
                return
            time.sleep(0.01)

        logger.warning(
            f"[FLUSH] Timeout: niet alle actieve cameras hadden verse frames binnen 10s "
            f"(actief: {self._active_keys})"
        )

    # -----------------------------------------------------------------------
    # Gesynchroniseerde capture — SOFTWARE TIMESTAMP MATCHING
    # -----------------------------------------------------------------------

    def get_synchronized_frames(self) -> SyncedTriple:
        # """
        # ✅ PURE SOFTWARE SYNC:
        # 1. Pak meest recente RPi frame als anchor (RPi loopt ~20 FPS).
        # 2. Zoek voor OpenMV & ESP32 het frame met dichtstbijzijnde timestamp.
        # 3. Geen events, geen waits, geen blocking — directe return.
        #
        # Voordelen:
        # - Geen sync-timeout die hoofddraad blokkeert
        # - Robuust tegen seriële latency (OpenMV ~1.7s, ESP32 stream)
        # - ESP32 buffer vult continu (geen wait op trigger)
        # - Sync diff blijft stabiel <100ms
        # """
        return self._synchronize(self.rpi_buffer.get_latest())

    def get_live_triple(self) -> SyncedTriple:
        """Like get_synchronized_frames(), but the RPi frame is the small lores livestream
        image (frame_data = BGR, ~720p). Falls back to the full-resolution path when the
        camera has no lores stream."""
        if not self._lores_available():
            return self.get_synchronized_frames()
        f = self.rpi_live_buffer.get_latest()
        anchor = replace(f, frame_data=f.live_data) if f is not None and f.live_data is not None else None
        return self._synchronize(anchor)

    def _synchronize(self, anchor: Optional[TimestampedFrame]) -> SyncedTriple:
        anchor_ts = anchor.timestamp if anchor else time.time()

        # --- 2. Zoek beste match in buffers op basis van timestamp ---
        openmv_frame = None
        esp32_frame = None

        if 'openmv' in self._active_keys:
            openmv_frame = (
                    self.openmv_buffer.get_by_timestamp(anchor_ts, self.sync_tolerance_ms)
                    or self.openmv_buffer.get_latest()
            )
        if 'esp32' in self._active_keys:
            esp32_frame = (
                    self.esp32_buffer.get_by_timestamp(anchor_ts, self.sync_tolerance_ms)
                    or self.esp32_buffer.get_latest()
            )

        # --- 3. Bereken max_time_diff voor diagnostiek ---
        frames = [f for f in (anchor, openmv_frame, esp32_frame) if f]
        max_diff = (
            (max(f.timestamp for f in frames) - min(f.timestamp for f in frames)) * 1000
            if len(frames) > 1 else 0.0
        )

        return SyncedTriple(
            rpi_frame=anchor,
            openmv_frame=openmv_frame if 'openmv' in self._active_keys else None,
            esp32_frame=esp32_frame if 'esp32' in self._active_keys else None,
            sync_timestamp=anchor_ts,
            max_time_diff=max_diff
        )

    def get_frames_after(self, t_ref: float, timeout_s: float = 10.0) -> SyncedTriple:
        """
        Wacht tot ELKE actieve camera een frame heeft waarvan de belichting na t_ref
        begon, en geef per camera het eerste zo'n frame terug. De traagste camera
        (OpenMV) bepaalt dus alleen de wachttijd; het gekozen moment is voor alle
        camera's (en alle Pi's) ~t_ref. Camera's die binnen timeout_s geen vers frame
        leveren krijgen None (nooit een oud frame).
        """
        # Frames of every camera are needed while we wait; each camera's demand is
        # released as soon as its frame is found (no more RPi copies while the
        # OpenMV is still busy).
        held = set(self._demand)
        self.demand_acquire(held)
        try:
            return self._get_frames_after(t_ref, timeout_s, held)
        finally:
            self.demand_release(held)

    def _get_frames_after(self, t_ref: float, timeout_s: float, held: set) -> SyncedTriple:
        bufs = {'rpi': self.rpi_buffer, 'openmv': self.openmv_buffer, 'esp32': self.esp32_buffer}
        cams = {'rpi': self.rpi_camera, 'openmv': self.openmv_camera, 'esp32': self.esp32_camera}
        keys = [k for k in bufs if k in self._active_keys]
        started = time.time()
        # Per camera its own patience: fast cameras should not make us wait the full timeout.
        deadlines = {k: started + min(timeout_s, self.FRESH_TIMEOUT_S.get(k, timeout_s)) for k in keys}
        reasons = {}
        # A camera that is no longer running (unplugged / reconnect failed) cannot deliver: don't wait.
        for k in keys:
            if not (cams[k] and cams[k].is_running):
                deadlines[k] = 0.0
                reasons[k] = "camera niet actief"
        found = {}
        while True:
            seq = self._put_seq          # read before looking: a put after this wakes us below
            now = time.time()
            for k in keys:
                if k not in found:
                    f = bufs[k].get_first_after(t_ref)
                    if f is not None:
                        found[k] = f
                        if k in held:
                            held.discard(k)
                            self.demand_release([k])
            pending = [k for k in keys if k not in found and now < deadlines[k]]
            if not pending or self.stop_event.is_set():
                break
            wake = min(deadlines[k] for k in pending) - time.time()
            with self._frame_cond:
                if self._put_seq == seq:
                    self._frame_cond.wait(timeout=max(0.0, min(wake, 0.25)))

        now = time.time()
        waited_ms = {k: round((found[k].timestamp - t_ref) * 1000) for k in found}
        missing = [k for k in keys if k not in found]
        if missing:
            detail = {}
            for k in missing:
                last = bufs[k].get_latest()
                detail[k] = reasons.get(k) or (
                    f"laatste frame {now - last.timestamp:.1f}s oud, buffer={bufs[k].size()}"
                    if last else "buffer leeg")
            logger.warning(f"[SYNC] Geen vers frame voor: {detail} (na {now - started:.1f}s)")
        else:
            logger.info(f"[SYNC] Alle camera's vers; frame-ts na t_ref (ms): {waited_ms}")

        frames = list(found.values())
        max_diff = (
            (max(f.timestamp for f in frames) - min(f.timestamp for f in frames)) * 1000
            if len(frames) > 1 else 0.0
        )
        return SyncedTriple(
            rpi_frame=found.get('rpi'),
            openmv_frame=found.get('openmv'),
            esp32_frame=found.get('esp32'),
            sync_timestamp=min((f.timestamp for f in frames), default=t_ref),
            max_time_diff=max_diff
        )

    # -----------------------------------------------------------------------
    # Gecomprimeerde frames  (voor transmissie)
    # -----------------------------------------------------------------------

    def get_compressed_frames(self, compression: str = 'jpeg',
                              quality: int = 75) -> Dict[str, Any]:
        """Retourneert frames als bytes, klaar voor transmissie."""
        synced = self.get_synchronized_frames()

        rpi_bytes = FrameCodec.compress_rgb_gray(
            synced.rpi_frame.frame_data, compression, quality
        ) if synced.rpi_frame else b''

        if synced.openmv_frame:
            cam = self.openmv_camera
            if cam and cam.raw_radiometric:
                openmv_bytes = FrameCodec.compress_thermal(synced.openmv_frame.frame_data)
            else:
                openmv_bytes = FrameCodec.compress_rgb_gray(
                    synced.openmv_frame.frame_data, compression, max(quality, 85)
                )
        else:
            openmv_bytes = b''

        esp32_bytes = FrameCodec.compress_thermal(
            synced.esp32_frame.frame_data
        ) if synced.esp32_frame else b''

        return {
            'rpi': rpi_bytes,
            'openmv': openmv_bytes,
            'esp32': esp32_bytes,
            'timestamps': {
                'rpi': synced.rpi_frame.timestamp if synced.rpi_frame else None,
                'openmv': synced.openmv_frame.timestamp if synced.openmv_frame else None,
                'esp32': synced.esp32_frame.timestamp if synced.esp32_frame else None,
            },
            'max_diff_ms': synced.max_time_diff,
            'is_valid': synced.is_valid()
        }

    # -----------------------------------------------------------------------
    # Status
    # -----------------------------------------------------------------------

    def print_status(self) -> None:
        now = time.time()
        counts = self._frame_counts.copy()
        prev_t, prev_counts = self._status_prev
        self._status_prev = (now, counts)
        span = max(now - prev_t, 1e-6)
        fps = (counts - prev_counts) / span          # over the last interval, not since start
        r, o, e = counts

        def _cam(name, key, camera, extra=""):
            if not (camera and camera.is_running):
                state = "UIT"
            elif getattr(camera, 'trigger_on_demand', False) and not self.has_demand(key):
                state = "idle"                       # only snaps while a request is pending
            else:
                state = "run"
            last = self._last_ts.get(key)
            age = f"{now - last:.1f}s" if last else "-"
            return f"{name}[{state} laatste={age}]{extra}"

        omv = self.openmv_camera
        omv_diag = ""
        if omv is not None:
            omv_diag = " [RAW]" if omv.raw_radiometric else " [U8]"
            if omv.last_latency_ms is not None:
                omv_diag += (f" omv(trigger->1e byte={omv.last_latency_ms:.0f}ms "
                             f"overdracht={omv.last_transfer_ms:.0f}ms)")
        esp = self.esp32_camera
        esp_diag = (f" esp(connects={esp.connects} herstart={esp.restarts} leeg={esp.empty_reads} "
                    f"crc={esp.bad_frames} resync={esp.resyncs})"
                    if esp is not None and hasattr(esp, "restarts") else "")
        if esp is not None and hasattr(esp, "diag_line"):
            d = esp.diag_line()
            if d:
                esp_diag += f" esp-diag({d})"
        demand_txt = ','.join(f'{k}:{v}' for k, v in self._demand.items() if v) or '-'
        print(
            f"--- STATUS: "
            f"{_cam('RPi', 'rpi', self.rpi_camera)} "
            f"{_cam('OMV', 'openmv', omv, omv_diag)} "
            f"{_cam('ESP', 'esp32', esp, esp_diag)} | "
            f"vraag={demand_txt} | "
            f"totaal: rpi={r} omv={o} esp={e} | "
            f"fps: rpi={fps[0]:.1f} omv={fps[1]:.1f} esp={fps[2]:.1f} ---",
            flush=True
        )