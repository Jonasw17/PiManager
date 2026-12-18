#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# """MultiCameraManager — Free-run architecture met timestamp-based sync (v3.0.0)"""
import threading
import time
import zlib
from collections import deque
from dataclasses import dataclass
from typing import Optional, Tuple, Dict, Any, List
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
    # RPi only: the ISP's small YUV420 copy of the same exposure (livestream), see
    # RPiNOIRCamera.LORES_HEIGHT. Shape (h * 3 // 2, stride), I420 plane layout.
    lores: Optional[np.ndarray] = None
    lores_size: Optional[Tuple[int, int]] = None  # (w, h) of the lores image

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

    def __init__(self, capacity: int = 10):
        self.buffer = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def put(self, item: TimestampedFrame) -> None:
        with self._lock:
            self.buffer.append(item)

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
        """Verliesvrije PNG-compressie voor uint8 beelden (RPi NOIR captatie).
        Level 1 + RLE strategy: measured on rpi-17/18 (3280x2464) 1.4 s and ~5% smaller
        files vs 2.6-2.9 s for the old level 3. Still lossless: same pixels."""
        if frame is None or frame.size == 0:
            return b''
        arr = np.ascontiguousarray(frame)
        if arr.dtype != np.uint8:
            arr = arr.astype(np.uint8)
        params = [cv2.IMWRITE_PNG_COMPRESSION, 1, cv2.IMWRITE_PNG_STRATEGY, cv2.IMWRITE_PNG_STRATEGY_RLE]
        _, buf = cv2.imencode('.png', arr, params)
        return buf.tobytes()

    # Livestream look. rpi-01's client converts the lores YUV with cv2.COLOR_YUV2BGR_I420, which
    # treats picamera2's full-range YUV as video range (16-235): darker shadows, brighter highlights,
    # ~14% more saturation. True = the same look on this Pi, by stretching the planes the same way
    # before the JPEG (lookup tables, ~1 ms). False = the exact colours of the photos. Only the
    # livestream; captures use the RGB main stream and are never affected.
    LIVE_VIDEO_RANGE_LOOK = True
    _LUT_Y = np.clip(np.round((np.arange(256) - 16) * 255 / 219), 0, 255).astype(np.uint8)
    _LUT_C = np.clip(np.round((np.arange(256) - 128) * 255 / 224 + 128), 0, 255).astype(np.uint8)

    @staticmethod
    def compress_yuv420_jpeg(yuv: np.ndarray, width: int, height: int,
                             quality: int = 60) -> bytes:
        """JPEG straight from picamera2's YUV420 (I420) array, without a conversion to BGR.
        The stream uses the full-range BT.601 colour space (sYCC, picamera2's default with
        an RGB main stream), the same YCbCr a JPEG holds, so the colours stay exact
        (unless LIVE_VIDEO_RANGE_LOOK stretches them to match rpi-01)."""
        import simplejpeg
        stride = yuv.shape[1]
        cs, ch, cw = stride // 2, height // 2, width // 2
        y = yuv[:height, :width]
        chroma = yuv[height:height + ch].reshape(-1)   # U plane, then V plane, each ch x cs
        u = chroma[:ch * cs].reshape(ch, cs)[:, :cw]
        v = chroma[ch * cs:2 * ch * cs].reshape(ch, cs)[:, :cw]
        if FrameCodec.LIVE_VIDEO_RANGE_LOOK:
            y = cv2.LUT(np.ascontiguousarray(y), FrameCodec._LUT_Y)
            u = cv2.LUT(np.ascontiguousarray(u), FrameCodec._LUT_C)
            v = cv2.LUT(np.ascontiguousarray(v), FrameCodec._LUT_C)
        return simplejpeg.encode_jpeg_yuv_planes(
            np.ascontiguousarray(y), np.ascontiguousarray(u), np.ascontiguousarray(v),
            quality=quality)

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
    # The ISP scales every frame down to this height as a second ("lores") stream, for the
    # livestream: copying and encoding a ~1 MB image instead of the 24 MB full frame.
    LORES_HEIGHT = 720

    def __init__(self, camera_id: int = 0,
                 resolution: Tuple[int, int] = (1920, 1440),
                 controls: Optional[Dict[str, Any]] = None):
        self.camera_id = camera_id
        self.resolution = resolution
        # Extra libcamera controls from the config, e.g. a fixed exposure for static
        # measurements: {"AeEnable": false, "ExposureTime": 10000, "AnalogueGain": 2.0}
        self.controls = dict(controls or {})
        self.frame_number = 0
        self.camera = None
        self.is_running = False
        self.lores_size: Optional[Tuple[int, int]] = None  # (w, h); None = no lores stream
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

            self._configure()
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
            logger.info(f"[OK] RPi NOIR activated at {self.resolution}")
        except Exception as e:
            logger.error(f"[FAIL] RPi setup error: {e}")
            self.is_running = False

    def _configure(self):
        """Full-resolution RGB main stream, plus (when the main stream is taller than
        LORES_HEIGHT) a small YUV420 lores stream for the livestream. Without the lores
        stream (configure refused) the livestream falls back to scaling the main frame."""
        w, h = self.resolution
        self.lores_size = None
        if h > self.LORES_HEIGHT:
            lw = max(64, int(round(self.LORES_HEIGHT * w / h / 32)) * 32)
            try:
                config = self.camera.create_video_configuration(
                    main={"size": self.resolution, "format": "RGB888"},
                    lores={"size": (lw, self.LORES_HEIGHT), "format": "YUV420"}
                )
                self.camera.configure(config)
                self.lores_size = tuple(self.camera.camera_config["lores"]["size"])
                logger.info(f"[OK] RPi NOIR: lores-stream {self.lores_size} voor de livestream")
                return
            except Exception as e:
                logger.warning(f"[WARN] RPi NOIR: geen lores-stream ({e}); livestream schaalt het hoofdbeeld")
        config = self.camera.create_video_configuration(
            main={"size": self.resolution, "format": "RGB888"}
        )
        self.camera.configure(config)

    def read_frame(self, copy_pixels: bool = True,
                   copy_lores: bool = False) -> Optional[TimestampedFrame]:
        """copy_pixels=False keeps the pipeline running (timestamps, status) without
        the expensive pixel copy; such frames carry frame_data=None. copy_lores copies
        the small lores image (livestream) into frame.lores."""
        if not self.is_running:
            return None
        try:
            request = self.camera.capture_request()
            frame_data = request.make_array("main") if copy_pixels else None
            lores = request.make_array("lores") if copy_lores and self.lores_size else None

            # SensorTimestamp = nanoseconden monotonic sinds boot (hardware klok),
            # gekoppeld aan de start van het frame op de sensor.
            md = request.get_metadata()
            sensor_ts_ns = md.get('SensorTimestamp')
            exposure_us = md.get('ExposureTime')
            request.release()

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
                                    lores=lores,
                                    lores_size=self.lores_size if lores is not None else None)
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
    # """

    # Native USB ignores the baudrate; kept for UART-bridged variants of the board.
    KNOWN_BAUDS = (921600, 115200)
    START_CAPTURE_CMD = bytes.fromhex("233030304357524547423130324445")  # "#000CWREGB102DE"
    PREFIX = b"   #"
    MARKER = b"GFRA"
    IMAGE_OFFSET = 332
    # A previous frame older than this is no useful lower bound for the exposure.
    MAX_FRAME_GAP_S = 2.0

    def __init__(self, target_hwid_partial: str = "0416:B002",
                 baud_rate: int = 921600):
        self.hwid = target_hwid_partial.upper()
        # Configured baud first, then the other known ones (tried after a reconnect).
        self.baud_candidates = [baud_rate] + [b for b in self.KNOWN_BAUDS if b != baud_rate]
        self._baud_idx = 0
        self.ser = None
        self.is_running = False
        self.buffer = bytearray()
        self.frame_number = 0
        self.img_width, self.img_height = 80, 62
        self.IMAGE_SIZE_BYTES = self.img_width * self.img_height * 2
        # Diagnostics (shown in the STATUS line)
        self.connects = 0       # connection attempts
        self.empty_reads = 0    # 2 s periods without any byte
        self.bad_frames = 0     # frames with a wrong checksum
        self.resyncs = 0        # times bytes had to be skipped to find a frame start
        self.restarts = 0       # capture restarted with WREG B1=02 after a stall
        self._empty_streak = 0
        self._bad_streak = 0
        self._last_chunk_ts = time.time()      # arrival time of the newest bytes
        self._frame_ts: Optional[float] = None  # arrival of the current frame's header
        self._prev_frame_ts: Optional[float] = None
        self._connect()

    @property
    def baud_rate(self) -> int:
        return self.baud_candidates[self._baud_idx]

    def _next_baud(self, reason: str):
        """Switch to the next candidate baudrate (the next _connect() will use it)."""
        old = self.baud_rate
        self._baud_idx = (self._baud_idx + 1) % len(self.baud_candidates)
        logger.warning(f"[ESP32] {reason} - baudrate {old} -> {self.baud_rate}")

    def _connect(self):
        import serial
        import serial.tools.list_ports
        self.connects += 1
        try:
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
                self.buffer = bytearray()
                self._frame_ts = None
                self._prev_frame_ts = None
                self._empty_streak = 0
                handshake_ok = self._start_capture()
                self.is_running = True
                logger.info(f"[OK] ESP32 connected on {port} @ {self.baud_rate} baud "
                            f"(handshake {'ok' if handshake_ok else 'GEEN ANTWOORD'})")
            else:
                logger.warning(f"[ESP32] poort met hwid '{self.hwid}' niet gevonden op USB")
                self.is_running = False
        except Exception as e:
            logger.error(f"[FAIL] ESP32 connection error: {e}")
            self.is_running = False

    def _start_capture(self) -> bool:
        """(Re)start continuous capture; True when the firmware acknowledged the write."""
        for _ in range(3):
            self.ser.write(self.START_CAPTURE_CMD)
            self.ser.flush()
            reply = bytearray()
            deadline = time.time() + 0.5
            while time.time() < deadline and b"WREG" not in reply:
                n = self.ser.in_waiting
                if n:
                    reply.extend(self.ser.read(n))
                else:
                    time.sleep(0.02)
            # Acknowledgement = "   #0008WREG" + 4 checksum chars + NUL. Everything else
            # may already be frame data: keep it.
            ack = reply.find(b"WREG")
            rest = reply[ack + 9:] if ack >= 0 else reply
            if rest:
                self._last_chunk_ts = time.time()
                self.buffer.extend(rest)
            if ack >= 0:
                return True
        return False

    @staticmethod
    def _to_celsius(raw: np.ndarray) -> np.ndarray:
        """SenXor pixels are deci-Kelvin, or centi-Kelvin in high-resolution mode
        (register B9 bit 7; see AutoGain.c: /10 - 273 resp. /100 - 273). The two ranges do
        not overlap for -40..300 degC (2331..5731 vs 23315..57315), so the median tells."""
        scale = 100.0 if np.median(raw) > 15000 else 10.0
        return raw / scale - 273.15

    @staticmethod
    def _checksum_ok(frame: bytes) -> bool:
        try:
            sent = int(frame[-4:], 16)
        except ValueError:
            return False
        body = int(np.frombuffer(frame, dtype=np.uint8)[4:-4].sum(dtype=np.uint64)) & 0xFFFF
        # The firmware also summed the 4 bytes that sat in the checksum field before it
        # was written (memory just past the sensor frame): unknown, but each 0..255.
        # A shifted or corrupted frame passes this with a chance of ~1.6%.
        diff = (sent - body) & 0xFFFF
        return diff <= 4 * 255

    def _extract_frame(self) -> Optional[TimestampedFrame]:
        """Take one complete, checksum-verified frame out of the buffer (or None)."""
        buf = self.buffer
        while True:
            pos = buf.find(self.MARKER)
            if pos < 0:
                # Keep a tail that may hold the beginning of the next header.
                if len(buf) > 12:
                    del buf[:-12]
                    self.resyncs += 1
                return None
            start = pos - 8
            if start < 0 or buf[start:start + 4] != self.PREFIX:
                del buf[:pos + len(self.MARKER)]       # "GFRA" without header: not a frame
                self.resyncs += 1
                self._frame_ts = None
                continue
            if start > 0:
                del buf[:start]                         # junk before the header
                self.resyncs += 1
                self._frame_ts = None
            try:
                total = 8 + int(bytes(buf[4:8]), 16)
            except ValueError:
                total = 0
            if total < self.IMAGE_OFFSET + self.IMAGE_SIZE_BYTES + 4:
                del buf[:4]
                self.resyncs += 1
                self._frame_ts = None
                continue
            if self._frame_ts is None:
                self._frame_ts = self._last_chunk_ts   # header arrived with the newest bytes
            if len(buf) < total:
                return None                             # wait for the rest of the frame

            frame = bytes(buf[:total])
            if not self._checksum_ok(frame):
                # Typically a truncated frame that ran into the next header: skip only
                # this header and search again, so the next (good) frame is not lost.
                del buf[:len(self.PREFIX)]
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
            del buf[:total]
            ts, self._frame_ts = self._frame_ts, None
            prev, self._prev_frame_ts = self._prev_frame_ts, ts

            raw_vals = np.frombuffer(frame, dtype='<u2', count=self.img_width * self.img_height,
                                     offset=self.IMAGE_OFFSET).astype(np.float32)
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
        if not self.is_running or not self.ser:
            return None
        try:
            frame = self._extract_frame()       # a second frame may already be buffered
            if frame is not None:
                return frame
            # Read whatever has arrived (blocks for at least 1 byte, max 2 s): a frame is
            # complete as soon as its last byte is in and arrival times stay accurate.
            chunk = self.ser.read(max(1, self.ser.in_waiting))
            now = time.time()
            if not chunk:
                self.empty_reads += 1
                self._empty_streak += 1
                if self._empty_streak == 1:
                    # The firmware stops capturing by itself after errors: restart it.
                    self.restarts += 1
                    logger.warning("[ESP32] 2s geen data - opname herstarten (WREG B1=02)")
                    self._start_capture()
                elif self._empty_streak >= 3:
                    self._empty_streak = 0
                    self._next_baud("6s geen data")
                    self._connect()
                return None
            self._empty_streak = 0
            self._last_chunk_ts = now
            self.buffer.extend(chunk)
            return self._extract_frame()
        except Exception as e:
            logger.error(f"[RESET] ESP32 stream error: {e}")
            self._connect()
            return None

    def stop(self):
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

    def __init__(self, buffer_size: int = 10, sync_tolerance_ms: float = 3000):  # ✅ 3s default voor software matching
        self.buffer_size = buffer_size
        self.sync_tolerance_ms = sync_tolerance_ms

        # Buffers — vergroot voor betere timestamp-matching
        self.rpi_buffer = RingBuffer(capacity=buffer_size)
        self.openmv_buffer = RingBuffer(capacity=buffer_size)
        self.esp32_buffer = RingBuffer(capacity=buffer_size)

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
        # 'rpi_lores' = the livestream's small RPi image; it is never part of a capture.
        self._demand: Dict[str, int] = {'rpi': 0, 'openmv': 0, 'esp32': 0, 'rpi_lores': 0}
        self._demand_lock = threading.Lock()
        # Newest RPi frame that carries a lores image (only the newest is ever sent).
        self._rpi_lores_latest: Optional[TimestampedFrame] = None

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
                controls=kwargs.get('rpi_controls')
            )
        if openmv_enabled:
            self.openmv_camera = OpenMVCamera(
                target_vid_pid=kwargs.get('openmv_vid_pid', (0x37c5, 0x124a)),
                raw_radiometric=openmv_raw_radiometric
            )
        if esp32_enabled:
            self.esp32_camera = ESP32Camera(
                target_hwid_partial=kwargs.get('esp32_hwid', "0416:B002"),
                baud_rate=kwargs.get('esp32_baud', 921600)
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
                frame = camera.read_frame(copy_pixels=demand,
                                          copy_lores=self.has_demand(key + '_lores'))
            else:
                frame = camera.read_frame()
            if frame:
                self._frame_counts[idx] += 1
                self._last_ts[key] = frame.timestamp
                if frame.lores is not None:
                    self._rpi_lores_latest = frame
                if frame.frame_data is not None:
                    ring.put(frame)
            elif time.monotonic() - t0 < 0.001:
                # Returned immediately without a frame: avoid a CPU spin. (Blocking reads
                # that just waited for data are not delayed further.)
                time.sleep(0.01)

    # -----------------------------------------------------------------------
    # Demand (who needs pixels right now)
    # -----------------------------------------------------------------------

    CAPTURE_KEYS = ('rpi', 'openmv', 'esp32')

    def demand_acquire(self, keys=None) -> None:
        """Register a consumer for these cameras (default: all, for a capture)."""
        with self._demand_lock:
            for k in keys or self.CAPTURE_KEYS:
                self._demand[k] += 1

    def demand_release(self, keys=None) -> None:
        with self._demand_lock:
            for k in keys or self.CAPTURE_KEYS:
                self._demand[k] = max(0, self._demand[k] - 1)
            rpi_idle = self._demand['rpi'] == 0
            lores_idle = self._demand['rpi_lores'] == 0
        if rpi_idle:
            # Nobody needs the buffered full-resolution frames any more: free the memory.
            with self.rpi_buffer._lock:
                self.rpi_buffer.buffer.clear()
        if lores_idle:
            self._rpi_lores_latest = None   # a next livestream must not start with an old image

    def livestream_keys(self) -> List[str]:
        """Demand keys for the livestream: the lores stream when the camera has one."""
        cam = self.rpi_camera
        return ['rpi_lores'] if cam is not None and getattr(cam, 'lores_size', None) else ['rpi']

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

    def get_synchronized_frames(self, lores: bool = False) -> SyncedTriple:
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
        # --- 1. Anchor: meest recente RPi-frame ---
        # lores=True (livestream): the newest frame with a lores image; its frame_data
        # may be None (full-resolution pixels are only copied for a capture).
        anchor = self._rpi_lores_latest if lores else self.rpi_buffer.get_latest()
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
        held = set(self.CAPTURE_KEYS)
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
            time.sleep(0.005)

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