#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations
# RPi Camera Client - Livestream optimized (RPi-only) + lossless capture (v2.3.0)
import socket
import threading
import time
import json
import logging
import struct
import os
import queue
import re
import numpy as np
import subprocess
from concurrent.futures import ThreadPoolExecutor
from multi_camera_manager import MultiCameraManager, SyncedTriple, FrameCodec, ESP32Camera

ESP32Camera_OPTION_KEYS = ESP32Camera._OPTION_KEYS

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("RPiClient")

# The bytes that matter for finding where a JSON command ends.
_JSON_SPECIAL = re.compile(rb'[{}"\\]')


def get_primary_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def wait_for_ip_in_subnet(prefix="192.168.0.", timeout_s=90, interval_s=1.0) -> str | None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        ip = get_primary_ip()
        if ip.startswith(prefix) and not ip.startswith("169.254.") and ip != "127.0.0.1":
            logger.info(f"Geldig IP gedetecteerd: {ip}")
            return ip
        logger.info(f"Wachten op geldig IP (nu: {ip}) ...")
        time.sleep(interval_s)
    logger.error("Timeout: geen geldig IP binnen wachttijd")
    return None


def get_pi_id_from_ip_address(ip: str) -> str | None:
    try:
        last = int(ip.split(".")[-1])
        if 100 <= last <= 199:
            return f"rpi_{last - 100:02d}"
        return None
    except:
        return None


def get_hostname_from_pi_id(pi_id):
    try:
        num = int(pi_id.split('_')[1])
        return f"RPI-{num:02d}"
    except:
        return "RPI-01"


_png_pool: ThreadPoolExecutor | None = None


def _png_executor() -> ThreadPoolExecutor:
    # One worker is enough: only the big RPi PNG is encoded off-thread (cv2 releases the GIL).
    global _png_pool
    if _png_pool is None:
        _png_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="png")
    return _png_pool


class FramePacket:
    MAGIC = b'RPIFRAMES'
    VERSION = 2

    # Max hoogte voor RPi-frames in livestream-modus.
    LIVESTREAM_MAX_HEIGHT = 720

    @staticmethod
    def serialize(pi_id: str, triple: SyncedTriple, request_id: str,
                  use_compression: bool = True,
                  compression_quality: int = 60,
                  lossless: bool = False,
                  openmv_raw_radiometric: bool = True,
                  is_livestream: bool = False) -> bytes:
        import cv2
        from multi_camera_manager import FrameCodec

        message = bytearray()
        message.extend(FramePacket.MAGIC)
        message.append(FramePacket.VERSION)
        message.extend(pi_id.encode('utf-8')[:32].ljust(32, b'\x00'))
        message.extend(request_id.encode('utf-8')[:32].ljust(32, b'\x00'))

        metadata = {
            'timestamp': time.time(),
            'capture_timestamp': triple.sync_timestamp,
            'sync_ms': triple.max_time_diff,
            'compressed': use_compression,
            'lossless': lossless,
            'is_livestream': is_livestream,
            # Per-camera capture time (also for cameras not sent in livestream),
            # lets the server detect a camera whose frame stopped refreshing.
            'camera_ts': {},
            # Earliest possible start of each exposure (see TimestampedFrame.start_ts);
            # the server checks this against the moment the LEDs were switched.
            'camera_start_ts': {},
            'camera_frame_no': {},
            'camera_exposure_us': {},
            'frames': {}
        }
        for key, f in (('rpi', triple.rpi_frame), ('openmv', triple.openmv_frame),
                       ('esp32', triple.esp32_frame)):
            if f is None:
                continue
            metadata['camera_ts'][key] = f.timestamp
            metadata['camera_start_ts'][key] = f.start_ts
            metadata['camera_frame_no'][key] = f.frame_number
            if f.exposure_us is not None:
                metadata['camera_exposure_us'][key] = f.exposure_us

        frame_payload = bytearray()

        # Start the (slow, lossless) RPi PNG now; the thermal compression below overlaps with it.
        png_future = None
        if use_compression and lossless and triple.rpi_frame is not None:
            png_future = _png_executor().submit(FrameCodec.compress_png_lossless,
                                                triple.rpi_frame.frame_data)

        for key, frame, prefix in [
            ('rpi', triple.rpi_frame, b'RPi\x00'),
            ('openmv', triple.openmv_frame, b'OPM\x00'),
            ('esp32', triple.esp32_frame, b'ESP\x00')
        ]:
            if frame is None:
                continue

            # LIVESTREAM: Skip OpenMV & ESP32 tijdens livestream
            if is_livestream and key != 'rpi':
                continue

            if use_compression:
                if key == 'esp32':
                    compressed = FrameCodec.compress_thermal(frame.frame_data)
                    dtype = 'compressed_thermal'

                elif key == 'openmv':
                    if lossless or openmv_raw_radiometric:
                        compressed = FrameCodec.compress_thermal(frame.frame_data)
                        dtype = 'compressed_thermal'
                    else:
                        compressed = FrameCodec.compress_rgb_gray(
                            frame.frame_data, 'jpeg', max(compression_quality, 85)
                        )
                        dtype = 'compressed_jpeg'

                else:  # key == 'rpi'
                    if lossless:
                        compressed = (png_future.result() if png_future is not None
                                      else FrameCodec.compress_png_lossless(frame.frame_data))
                        dtype = 'compressed_png'
                    else:
                        frame_data = frame.frame_data
                        if is_livestream:
                            frame_data = FrameCodec.resize_for_livestream(
                                frame_data, FramePacket.LIVESTREAM_MAX_HEIGHT
                            )
                        compressed = FrameCodec.compress_rgb_gray(
                            frame_data, 'jpeg', compression_quality
                        )
                        dtype = 'compressed_jpeg'

                frame_payload.extend(prefix)
                frame_payload.extend(struct.pack('<I', len(compressed)))
                frame_payload.extend(compressed)
                metadata['frames'][key] = {
                    'shape': list(frame.frame_data.shape),
                    'dtype': dtype,
                    'original_dtype': str(frame.frame_data.dtype)
                }

            else:
                # Fallback naar raw
                is_thermal = (key == 'esp32') or (key == 'openmv' and openmv_raw_radiometric)
                raw_dtype = 'float32' if is_thermal else 'uint8'
                d = frame.frame_data.astype(raw_dtype).tobytes()
                frame_payload.extend(prefix)
                frame_payload.extend(struct.pack('<I', len(d)))
                frame_payload.extend(d)
                metadata['frames'][key] = {
                    'shape': list(frame.frame_data.shape),
                    'dtype': raw_dtype
                }

        meta_json = json.dumps(metadata).encode('utf-8')
        message.extend(struct.pack('<I', len(meta_json)))
        message.extend(meta_json)
        message.extend(frame_payload)
        return bytes(message)


class RPiCameraClient:
    """
    RPi Camera Client v2.3.0

    Changes vs v2.2.0:
      - Added GET_CONFIG command handler:
        * Server sends GET_CONFIG after registration to fetch the Pi's actual config
        * Pi responds with CONFIG_RESPONSE containing its camera_config.json (base64)
        * Server saves this as camera_config_{pi_id}.json for accurate per-Pi state
        * _send_lock ensures no concurrent sendall() with frame/livestream threads
    """

    LIVESTREAM_FPS = 15
    REQUEST_FRESH_TIMEOUT_S = 10.0  # OpenMV needs ~1.7s per frame, up to 2 frames

    def __init__(self, config: dict):
        self.config = config
        self.pi_id = config['pi_id']
        self.pi_name = config.get('pi_name', 'Unknown_Pi')
        self.manager = None
        self.socket = None
        self.connected = False
        self.stop_event = threading.Event()
        self.retry_count = 0
        self.max_retries = 0  # 0 = retry forever

        # Same default as MultiCameraManager and the generated config (uint8 firmware).
        self._openmv_raw = config.get('cameras', {}).get(
            'openmv_lepton', {}
        ).get('raw_radiometric', False)

        # One lock for all socket.sendall() calls.
        self._send_lock = threading.Lock()

        # Livestream push state
        self._livestream_active = False
        self._livestream_thread: threading.Thread | None = None

        # TCP receive buffer for multi-command parsing
        self._reset_parser()

        # Frame requests are handled one at a time by a single worker: overlapping
        # requests no longer start a thread each (memory/CPU on full-res captures).
        self._capture_queue: queue.Queue = queue.Queue()
        self._capture_thread: threading.Thread | None = None

    def initialize(self):
        bs = self.config.get('buffer_settings', {})
        # Optional: PNG level for lossless captures (lossless at every level, only speed/size differ).
        png_level = self.config.get('encoding', {}).get('png_compression')
        if png_level is not None:
            FrameCodec.PNG_COMPRESSION = int(png_level)
        self.manager = MultiCameraManager(
            buffer_size=bs.get('buffer_size', 10),
            sync_tolerance_ms=bs.get('sync_tolerance_ms', 500),
            rpi_buffer_size=bs.get('rpi_buffer_size'),
            openmv_buffer_size=bs.get('openmv_buffer_size'),
            esp32_buffer_size=bs.get('esp32_buffer_size')
        )
        cam = self.config['cameras']
        lores = cam['rpi_noir'].get('lores_size', [960, 720])   # null/[] = livestream from full image
        esp_cfg = cam['esp32_thermal']
        return self.manager.initialize_cameras(
            rpi_enabled=cam['rpi_noir']['enabled'],
            openmv_enabled=cam['openmv_lepton']['enabled'],
            esp32_enabled=cam['esp32_thermal']['enabled'],
            rpi_resolution=tuple(cam['rpi_noir']['resolution']),
            openmv_vid_pid=tuple(cam['openmv_lepton']['vid_pid']),
            esp32_hwid=cam['esp32_thermal']['hwid_partial'],
            esp32_baud=cam['esp32_thermal'].get('baud_rate', 921600),
            rpi_controls=cam['rpi_noir'].get('controls'),
            rpi_lores_size=tuple(lores) if lores else None,
            esp32_options={k: esp_cfg[k] for k in ESP32Camera_OPTION_KEYS if k in esp_cfg},
            openmv_raw_radiometric=self._openmv_raw
        )

    # -----------------------------------------------------------------------
    # Connection
    # -----------------------------------------------------------------------

    def _connect_to_server(self) -> bool:
        host = self.config['network']['server_host']
        port = self.config['network']['server_port']
        try:
            if self.socket:
                try:
                    self.socket.close()
                except:
                    pass
            self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.socket.settimeout(10.0)
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Notice a dead connection (PC app restarted or closed without a goodbye, cable pulled).
            # Without this, recv() below waits forever and the Pi never connects again.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 10)   # first check after 10 s of silence
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)   # then every 5 s
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)     # dead after 3 unanswered checks
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 30000)  # or 30 s of unacknowledged sends
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2 ** 17)
            self.socket.connect((host, port))
            reg_msg = {
                'type': 'REGISTER',
                'pi_id': self.pi_id,
                'pi_name': self.pi_name,
                'cameras': {k: v['enabled'] for k, v in self.config['cameras'].items()}
            }
            self.socket.sendall(json.dumps(reg_msg).encode('utf-8'))
            self.connected = True
            self.socket.settimeout(None)
            self.retry_count = 0
            self._reset_parser()
            logger.info(f"[OK] Connected to server at {host}:{port}")
            return True
        except Exception as e:
            self.retry_count += 1
            # Exponential backoff: 5s, 10s, 20s, 40s, max 60s
            backoff = min(5 * (2 ** min(self.retry_count - 1, 3)), 60)
            logger.warning(f"[RETRY] Connection failed ({e}). Attempt {self.retry_count}, waiting {backoff}s ...")
            self.connected = False
            time.sleep(backoff)
            return False

    # -----------------------------------------------------------------------
    # TCP command parsing
    # -----------------------------------------------------------------------

    def _parse_commands(self, new_data: bytes) -> list[dict]:
        """
        Appends new data to the internal buffer and returns a list of fully
        received JSON commands. Each recv() call may contain multiple commands
        (TCP coalescing) or an incomplete command (TCP fragmentation).
        Both cases are handled correctly.
        """
        # The scan resumes where the previous recv() stopped (the old parser rescanned the
        # whole buffer byte by byte in Python after every 4 KB: minutes for an UPLOAD_FILE
        # of a few MB). A regex jumps to the next brace/quote/backslash, so a long base64
        # string is skipped in C, and braces inside strings no longer count.
        buf = self._recv_buf
        buf += new_data
        commands = []
        while True:
            if self._depth == 0:
                start = buf.find(b'{')
                if start == -1:
                    buf.clear()
                    break
                if start > 0:
                    del buf[:start]
                self._scan_pos, self._depth, self._in_str = 1, 1, False

            end = -1
            pos = self._scan_pos
            while True:
                m = _JSON_SPECIAL.search(buf, pos)
                if m is None:
                    pos = max(pos, len(buf))   # pos > len: the next byte is escaped
                    break
                c = buf[m.start()]
                pos = m.start() + 1
                if self._in_str:
                    if c == 0x5C:              # backslash: skip the escaped byte
                        pos += 1
                    elif c == 0x22:            # closing quote
                        self._in_str = False
                elif c == 0x22:
                    self._in_str = True
                elif c == 0x7B:
                    self._depth += 1
                elif c == 0x7D:
                    self._depth -= 1
                    if self._depth == 0:
                        end = pos
                        break

            if end == -1:
                self._scan_pos = pos           # incomplete: wait for more data
                break

            try:
                commands.append(json.loads(bytes(buf[:end]).decode('utf-8')))
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            del buf[:end]
            self._scan_pos, self._depth, self._in_str = 0, 0, False

        return commands

    def _reset_parser(self):
        self._recv_buf = bytearray()
        self._scan_pos = 0      # where the scan of the current object continues
        self._depth = 0         # brace depth of the current object (0 = between objects)
        self._in_str = False    # inside a JSON string

    # -----------------------------------------------------------------------
    # Push-based livestream
    # -----------------------------------------------------------------------

    def _livestream_loop(self):
        """
        Pushes frames continuously to the server without waiting for requests.
        LIVESTREAM: only RPi NOIR is sent.
        Absolute deadline timing prevents drift on CPU spikes.
        _send_lock serializes sendall() with REQUEST_FRAMES threads.
        """
        from collections import deque
        interval = 1.0 / self.LIVESTREAM_FPS
        logger.info(f"[LIVE] Livestream push started ({self.LIVESTREAM_FPS} FPS target)")

        _timing = {
            'sync': deque(maxlen=20),
            'encode': deque(maxlen=20),
            'send': deque(maxlen=20),
            'total': deque(maxlen=20)
        }
        _last_log = time.time()

        next_frame_at = time.monotonic()

        while self._livestream_active and not self.stop_event.is_set():
            t0 = time.monotonic()

            if self.connected and self.manager:
                try:
                    t_sync_start = time.monotonic()
                    # Non-blocking: returns the newest buffered frames.
                    triple = self.manager.get_live_triple()
                    t_sync_end = time.monotonic()

                    if triple.rpi_frame is None:
                        next_frame_at += interval
                        remaining = next_frame_at - time.monotonic()
                        if remaining > 0:
                            time.sleep(remaining)
                        continue

                    _timing['sync'].append((t_sync_end - t_sync_start) * 1000)

                    req_id = f"live_{int(time.time() * 1000)}"

                    t_enc_start = time.monotonic()
                    packet = FramePacket.serialize(
                        self.pi_id, triple, req_id,
                        use_compression=True,
                        compression_quality=60,
                        lossless=False,
                        openmv_raw_radiometric=self._openmv_raw,
                        is_livestream=True
                    )
                    t_enc_end = time.monotonic()
                    _timing['encode'].append((t_enc_end - t_enc_start) * 1000)

                    t_send_start = time.monotonic()
                    with self._send_lock:
                        self.socket.sendall(packet)
                    t_send_end = time.monotonic()
                    _timing['send'].append((t_send_end - t_send_start) * 1000)

                    t1 = time.monotonic()
                    _timing['total'].append((t1 - t0) * 1000)

                    if time.time() - _last_log >= 2.0 and len(_timing['total']) == 20:
                        avg = {k: sum(v) / len(v) for k, v in _timing.items()}
                        logger.info(
                            f"[LIVE] Total: {avg['total']:.1f}ms | "
                            f"Sync: {avg['sync']:.1f}ms | "
                            f"Encode: {avg['encode']:.1f}ms | "
                            f"Send: {avg['send']:.1f}ms | "
                            f"Packet: {len(packet) // 1024}KB | "
                            f"SyncDiff: {triple.max_time_diff:.1f}ms"
                        )
                        _last_log = time.time()

                    logger.debug(f"[LIVE] Pushed {len(packet) // 1024}KB")

                except Exception as e:
                    logger.warning(f"[LIVE] Push failed: {e}")
                    self.connected = False
                    if self._livestream_active:
                        self._livestream_active = False
                        self.manager.demand_release(['rpi'], live=True)
                    break

            next_frame_at += interval
            remaining = next_frame_at - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            else:
                # Reset deadline to avoid burst sending after CPU spike
                next_frame_at = time.monotonic()

        logger.info("[LIVE] Livestream push stopped")

    def _start_livestream(self):
        """Start the push loop if not already active."""
        if not self._livestream_active and self.manager:
            self.manager.demand_acquire(['rpi'], live=True)   # livestream only needs the small RPi image
        self._livestream_active = True
        if not (self._livestream_thread and self._livestream_thread.is_alive()):
            self._livestream_thread = threading.Thread(
                target=self._livestream_loop, daemon=True
            )
            self._livestream_thread.start()

    def _stop_livestream(self):
        """Stop the push loop."""
        was_active, self._livestream_active = self._livestream_active, False
        if was_active and self.manager:
            self.manager.demand_release(['rpi'], live=True)
        if self._livestream_thread and self._livestream_thread.is_alive():
            self._livestream_thread.join(timeout=2.0)

    # -----------------------------------------------------------------------
    # Main worker loop
    # -----------------------------------------------------------------------

    def _worker_loop(self):
        self.manager.start()
        while not self.stop_event.is_set():
            if not self.connected:
                self._stop_livestream()
                if not self._connect_to_server():
                    continue
            try:
                raw_data = self.socket.recv(65536)
                if not raw_data:
                    logger.error("Server connection closed.")
                    self.connected = False
                    continue

                commands = self._parse_commands(raw_data)
                for cmd in commands:
                    self._handle_command(cmd)

            except Exception as e:
                logger.error(f"[ERROR] Network error: {e}")
                self.connected = False

    def _handle_command(self, cmd: dict):
        """Process one deserialized server command."""
        cmd_type = cmd.get('type')

        if cmd_type == 'LIVESTREAM_START':
            logger.info("[LIVE] Server requested livestream start")
            self._start_livestream()

        elif cmd_type == 'LIVESTREAM_STOP':
            logger.info("[LIVE] Server requested livestream stop")
            self._stop_livestream()

        elif cmd_type == 'REQUEST_FRAMES':
            req_id = cmd.get('request_id', 'manual')
            lossless = cmd.get('lossless', False)
            logger.info(f"[TX] Frame request: {req_id} | lossless={lossless}")
            # Reference time = receipt of the request on this Pi (independent of the PC clock).
            t_ref = time.time()
            # Start copying pixels / snapping now, even if the request has to queue.
            self.manager.demand_acquire()
            pending = self._capture_queue.qsize()
            if pending:
                logger.info(f"[TX] {req_id} wacht achter {pending} andere aanvraag/aanvragen")
            self._capture_queue.put((req_id, lossless, t_ref))

        elif cmd_type == 'TIME_SYNC':
            # Clock offset measurement: answer immediately with our own wall-clock time.
            t_pi = time.time()
            try:
                msg = json.dumps({
                    'type': 'TIME_SYNC_REPLY',
                    'seq': cmd.get('seq'),
                    't_pi': t_pi
                }).encode('utf-8')
                with self._send_lock:
                    self.socket.sendall(msg)
            except Exception as e:
                logger.debug(f"[TIME_SYNC] reply failed: {e}")

        elif cmd_type == 'SHUTDOWN':
            logger.info("[SHUTDOWN] Server commanded shutdown")
            self.stop()

        elif cmd_type == 'REBOOT':
            logger.info("[REBOOT] Server commanded reboot")
            self.stop()
            time.sleep(5)
            os.system('sudo reboot')

        elif cmd_type == 'GET_CONFIG':
            # ✅ v2.3.0: Stuur de huidige camera_config.json terug naar de server.
            # De server slaat dit op als camera_config_{pi_id}.json zodat de GUI
            # altijd de exacte Pi-specifieke config toont (niet een template-afgeleid bestand).
            import base64 as _b64
            try:
                cfg_path = os.path.expanduser('~/camera_config.json')
                with open(cfg_path, 'rb') as f:
                    content = f.read()
                msg = json.dumps({
                    'type': 'CONFIG_RESPONSE',
                    'content': _b64.b64encode(content).decode('ascii')
                }).encode('utf-8')
                with self._send_lock:
                    self.socket.sendall(msg)
                logger.info(f"[CONFIG] camera_config.json verzonden naar server ({len(content):,} bytes)")
            except Exception as e:
                logger.error(f"[CONFIG] Kan config niet verzenden: {e}")

        elif cmd_type == 'UPLOAD_FILE':
            # Veiligheidsmaatregelen:
            #   1. os.path.basename() → geen path-traversal (bijv. '../../etc/passwd')
            #   2. Maximale bestandsgrootte van 50 MB
            #   3. Atomisch schrijven via .tmp + os.replace() → geen gedeeltelijke writes
            #      die de lopende client kapot kunnen maken
            #   4. Alle uitzonderingen worden afgevangen; de main loop blijft altijd draaien
            import base64 as _b64
            filename = cmd.get('filename', '')
            content_b64 = cmd.get('content', '')
            if not filename or not content_b64:
                logger.warning("[FILE] UPLOAD_FILE ontvangen zonder bestandsnaam of inhoud — genegeerd")
            else:
                tmp_path = None
                try:
                    safe_name = os.path.basename(filename)  # path-traversal beveiliging
                    if not safe_name:
                        logger.warning("[FILE] Lege of ongeldige bestandsnaam — genegeerd")
                    else:
                        MAX_SIZE = 50 * 1024 * 1024  # 50 MB limiet
                        content = _b64.b64decode(content_b64)  # fout hier → geen schrijven
                        if len(content) > MAX_SIZE:
                            logger.error(
                                f"[FILE] '{safe_name}' te groot ({len(content):,} bytes > {MAX_SIZE:,}) — geweigerd"
                            )
                        else:
                            dest = os.path.expanduser(f'~/{safe_name}')
                            tmp_path = dest + '.tmp'
                            with open(tmp_path, 'wb') as f:
                                f.write(content)
                            os.replace(tmp_path, dest)  # atomisch op Linux (POSIX rename)
                            tmp_path = None  # succesvol vervangen, geen cleanup nodig
                            logger.info(
                                f"[FILE] Ontvangen en opgeslagen: '{safe_name}' → {dest} ({len(content):,} bytes)"
                            )
                except Exception as e:
                    logger.error(f"[FILE] Fout bij opslaan '{filename}': {e}")
                    # Verwijder temp-bestand als dat nog bestaat
                    if tmp_path:
                        try:
                            if os.path.exists(tmp_path):
                                os.remove(tmp_path)
                        except Exception:
                            pass

        else:
            if cmd_type:
                logger.warning(f"[CMD] Unknown command: {cmd_type}")

    # -----------------------------------------------------------------------
    # Lifecycle
    # -----------------------------------------------------------------------

    def _capture_worker(self):
        """Serve frame requests one by one, each with frames exposed after its own t_ref."""
        while not self.stop_event.is_set():
            job = self._capture_queue.get()
            if job is None:
                break
            req_id, lossless, t_ref = job
            released = False
            try:
                # Every active camera must deliver a frame exposed after t_ref.
                triple = self.manager.get_frames_after(t_ref, self.REQUEST_FRESH_TIMEOUT_S)
                t_captured = time.time()
                # Capture is done: no new frames needed while encoding / sending.
                self.manager.demand_release()
                released = True
                self._send_captured(req_id, triple)
                packet = FramePacket.serialize(
                    self.pi_id, triple, req_id,
                    use_compression=True,
                    compression_quality=75,
                    lossless=lossless,
                    openmv_raw_radiometric=self._openmv_raw,
                    is_livestream=False
                )
                t_encoded = time.time()
                if not self.connected:
                    logger.warning(f"[TX] {req_id}: geen verbinding meer - niet verzonden")
                    continue
                with self._send_lock:
                    self.socket.sendall(packet)
                logger.info(
                    f"[TX] {req_id}: opname {t_captured - t_ref:.2f}s | coderen "
                    f"{t_encoded - t_captured:.2f}s | verzenden {time.time() - t_encoded:.2f}s | "
                    f"{len(packet) / 1e6:.1f} MB"
                )
            except Exception as e:
                logger.warning(f"[TX] Failed to send frame {req_id}: {e}")
            finally:
                if not released:
                    self.manager.demand_release()

    def _send_captured(self, req_id: str, triple: SyncedTriple) -> None:
        """Tell the server right away that the images are taken (before the slow encode
        + transfer), so the operator may move again as soon as every Pi has captured."""
        if not self.connected:
            return
        frames = {'rpi': triple.rpi_frame, 'openmv': triple.openmv_frame,
                  'esp32': triple.esp32_frame}
        active = getattr(self.manager, '_active_keys', list(frames))
        msg = json.dumps({
            'type': 'CAPTURED',
            'request_id': req_id,
            'cameras': [k for k in active if frames.get(k) is not None],
            'missing': [k for k in active if frames.get(k) is None],
        }).encode('utf-8')
        try:
            with self._send_lock:
                self.socket.sendall(msg)
        except Exception as e:
            logger.debug(f"[TX] CAPTURED for {req_id} not sent: {e}")

    def start(self):
        self.thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.thread.start()
        self._capture_thread = threading.Thread(target=self._capture_worker, daemon=True)
        self._capture_thread.start()
        logger.info("Client started")

    def stop(self):
        self._stop_livestream()
        self.stop_event.set()
        self._capture_queue.put(None)
        if self.socket:
            self.socket.close()
        if self.manager:
            self.manager.stop()


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def load_or_create_config():
    config_path = os.path.expanduser("~/camera_config.json")
    if os.path.exists(config_path):
        logger.info(f"Loading config from {config_path}")
        with open(config_path, 'r') as f:
            return json.load(f)
    logger.warning(f"Config not found at {config_path}")
    logger.info("Creating default config...")
    ip = wait_for_ip_in_subnet("192.168.0.", timeout_s=90)
    if ip:
        auto_pi_id = get_pi_id_from_ip_address(ip)
        logger.info(f"IP {ip} -> auto pi_id {auto_pi_id}")
    else:
        logger.error("No valid IP found -> fallback rpi_01")
        auto_pi_id = None
    config = {
        "pi_id": auto_pi_id or "rpi_01",
        "pi_name": get_hostname_from_pi_id(auto_pi_id) if auto_pi_id else "RPI-01",
        "pi_description": "Raspberry Pi Camera Unit",
        "cameras": {
            "rpi_noir": {"enabled": True, "description": "RPi NOIR V2", "resolution": [3280, 2464]},
            "openmv_lepton": {
                "enabled": False,
                "description": "OpenMV Lepton",
                "vid_pid": [14277, 4682],
                "raw_radiometric": False
            },
            "esp32_thermal": {
                "enabled": False,
                "description": "ESP32 Thermal",
                "hwid_partial": "0416:B002",
                "baud_rate": 921600
            }
        },
        "buffer_settings": {
            "buffer_size": 10,
            "sync_tolerance_ms": 3000
        },
        "network": {"server_host": "192.168.0.1", "server_port": 8888},
        "storage": {"local_storage_enabled": False, "local_storage_dir": "/home/pi/camera_frames"},
        "logging": {"level": "INFO"}
    }
    try:
        os.makedirs(os.path.dirname(config_path), exist_ok=True)
        with open(config_path, 'w') as f:
            json.dump(config, f, indent=2)
        logger.info(f"Config saved to {config_path}")
    except Exception as e:
        logger.error(f"Could not save config: {e}")
    return config


def main():
    config = load_or_create_config()
    client = RPiCameraClient(config)
    if not client.initialize():
        logger.error("Camera initialization failed")
        return
    client.start()
    try:
        while True:
            time.sleep(10)
            if client.manager:
                client.manager.print_status()
    except KeyboardInterrupt:
        logger.info("Stopping client...")
        client.stop()
        logger.info("Client stopped gracefully")


if __name__ == "__main__":
    main()