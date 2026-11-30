"""Microphone input worker with energy-based Voice Activity Detection (VAD) and stream resilience."""

from __future__ import annotations

import logging
import math
import queue
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("jarvis.voice.audio_input")


class AudioInputWorker:
    """Non-blocking background microphone recorder with bounded buffering,

    energy-based VAD endpointing, and hardware stream recovery.
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        device_index: Optional[int] = None,
        energy_threshold: float = 0.015,
        silence_timeout_seconds: float = 1.2,
        max_record_seconds: float = 20.0,
        max_queue_frames: int = 300,
        on_audio_recorded: Optional[Callable[[Path], None]] = None,
        on_audio_level: Optional[Callable[[float], None]] = None,
        on_speech_start: Optional[Callable[[], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.device_index = device_index
        self.energy_threshold = energy_threshold
        self.silence_timeout_seconds = silence_timeout_seconds
        self.max_record_seconds = max_record_seconds
        self.max_queue_frames = max_queue_frames

        # Event hooks
        self.on_audio_recorded = on_audio_recorded
        self.on_audio_level = on_audio_level
        self.on_speech_start = on_speech_start
        self.on_error = on_error

        self._is_recording = False
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

        # Bounded frame queue preventing memory leaks
        self._audio_queue: queue.Queue = queue.Queue(maxsize=self.max_queue_frames)
        self._recorded_frames: List[bytes] = []
        self._current_level: float = 0.0

    @property
    def is_recording(self) -> bool:
        return self._is_recording

    @property
    def current_audio_level(self) -> float:
        return self._current_level

    @property
    def audio_queue(self) -> queue.Queue:
        return self._audio_queue

    @property
    def silence_timeout(self) -> float:
        return self.silence_timeout_seconds

    def set_audio_level_callback(self, callback: Optional[Callable[[float], None]]) -> None:
        """Register or update the callback for live RMS audio level streaming."""
        self.on_audio_level = callback

    def _calculate_rms(self, samples: Any) -> float:
        """Utility to calculate Root-Mean-Square audio energy."""
        try:
            import numpy as np
            if isinstance(samples, np.ndarray):
                return float(np.sqrt(np.mean(samples**2)))
            return 0.0
        except Exception:
            return 0.0

    def _audio_callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        """Callback handler processing individual raw audio buffers."""
        import numpy as np
        if status:
            logger.debug(f"Sounddevice callback status: {status}")

        rms = self._calculate_rms(indata)
        norm_level = min(1.0, rms * 8.0)
        self._current_level = norm_level

        if self.on_audio_level:
            try:
                self.on_audio_level(norm_level)
            except Exception:
                pass

        clamped = np.clip(indata, -1.0, 1.0)
        pcm_bytes = (clamped * 32767).astype(np.int16).tobytes()

        if self._audio_queue.full():
            try:
                self._audio_queue.get_nowait()
            except queue.Empty:
                pass
        self._audio_queue.put((pcm_bytes, rms))

    def save_wav(self, frames: List[Any], output_path: Path) -> Path:
        """Helper to save frame buffers to a 16kHz mono WAV file."""
        import numpy as np
        raw_bytes = []
        for f in frames:
            if isinstance(f, np.ndarray):
                clamped = np.clip(f, -1.0, 1.0)
                raw_bytes.append((clamped * 32767).astype(np.int16).tobytes())
            elif isinstance(f, bytes):
                raw_bytes.append(f)
            elif isinstance(f, tuple) and len(f) > 0 and isinstance(f[0], bytes):
                raw_bytes.append(f[0])

        with wave.open(str(output_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(b"".join(raw_bytes))
        return output_path

    def get_available_devices(self) -> List[Dict[str, Any]]:
        """Alias for get_available_input_devices."""
        return self.get_available_input_devices()

    @staticmethod
    def get_available_input_devices() -> List[Dict[str, Any]]:
        """Safely enumerate all system audio input devices."""
        devices: List[Dict[str, Any]] = []
        try:
            import sounddevice as sd
            all_devs = sd.query_devices()
            for idx, dev in enumerate(all_devs):
                if dev.get("max_input_channels", 0) > 0:
                    devices.append(
                        {
                            "index": idx,
                            "name": dev.get("name", f"Microphone {idx}"),
                            "channels": dev.get("max_input_channels", 1),
                            "sample_rate": dev.get("default_samplerate", 16000),
                            "is_default": idx == sd.default.device[0],
                        }
                    )
        except Exception as exc:
            logger.debug(f"Audio device query note: {exc}")
        return devices

    def start_recording(self) -> bool:
        """Begin listening on microphone in background thread."""
        with self._lock:
            if self._is_recording:
                return True

            self._stop_event.clear()
            self._is_recording = True
            # Clear previous buffers
            while not self._audio_queue.empty():
                try:
                    self._audio_queue.get_nowait()
                except queue.Empty:
                    break
            self._recorded_frames.clear()

            self._thread = threading.Thread(target=self._record_loop, daemon=True)
            self._thread.start()
            logger.info("Microphone worker thread started with VAD monitoring.")
            return True

    def stop_recording(self) -> Optional[Path]:
        """Stop listening and save buffered speech to a temporary WAV file."""
        with self._lock:
            if not self._is_recording:
                return None

            self._stop_event.set()
            self._is_recording = False

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)

        wav_path = self.export_recorded_audio()
        logger.info(f"Microphone worker stopped. Audio saved to: {wav_path}")
        return wav_path

    def export_recorded_audio(self, output_path: Optional[Path] = None) -> Optional[Path]:
        """Write in-memory audio frames to a standardized 16kHz mono WAV file."""
        with self._lock:
            if not self._recorded_frames:
                return None
            frames_copy = list(self._recorded_frames)

        if not output_path:
            temp_file = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            output_path = Path(temp_file.name)
            temp_file.close()

        try:
            with wave.open(str(output_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)  # 16-bit PCM
                wf.setframerate(self.sample_rate)
                wf.writeframes(b"".join(frames_copy))
            return output_path
        except Exception as exc:
            logger.error(f"Failed to export WAV audio: {exc}")
            return None

    def _record_loop(self) -> None:
        """Background audio capture and VAD endpointing stream."""
        try:
            import numpy as np
            import sounddevice as sd

            # Validate device selection
            selected_device = self.device_index
            try:
                if selected_device is not None:
                    sd.check_input_settings(device=selected_device, samplerate=self.sample_rate, channels=1)
            except Exception as d_exc:
                logger.warning(f"Device index {selected_device} unavailable ({d_exc}); falling back to default mic.")
                selected_device = None

            speech_active = False
            last_speech_time = time.time()
            record_start_time = time.time()

            def audio_callback(indata, frames, time_info, status):
                if status:
                    logger.debug(f"Sounddevice callback status: {status}")

                # 1. Compute RMS energy level
                try:
                    rms = float(np.sqrt(np.mean(indata**2)))
                except Exception:
                    rms = 0.0

                # Normalize level (0.0 to 1.0)
                norm_level = min(1.0, rms * 8.0)
                self._current_level = norm_level

                if self.on_audio_level:
                    try:
                        self.on_audio_level(norm_level)
                    except Exception:
                        pass

                # Convert float32 [-1.0, 1.0] to int16 bytes
                clamped = np.clip(indata, -1.0, 1.0)
                pcm_bytes = (clamped * 32767).astype(np.int16).tobytes()

                # Bounded queue protection
                if self._audio_queue.full():
                    try:
                        self._audio_queue.get_nowait()
                    except queue.Empty:
                        pass
                self._audio_queue.put((pcm_bytes, rms))

            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                device=selected_device,
                callback=audio_callback,
                blocksize=1024,
            ):
                while not self._stop_event.is_set():
                    try:
                        pcm_chunk, rms_val = self._audio_queue.get(timeout=0.1)
                        self._recorded_frames.append(pcm_chunk)

                        now = time.time()
                        # VAD: Check if speech energy exceeds threshold
                        if rms_val >= self.energy_threshold:
                            if not speech_active:
                                speech_active = True
                                if self.on_speech_start:
                                    self.on_speech_start()
                            last_speech_time = now

                        # Silence endpointing: User was speaking, but has now been quiet
                        if speech_active and (now - last_speech_time >= self.silence_timeout_seconds):
                            logger.info("VAD endpoint detected silence after speech. Auto-completing capture.")
                            break

                        # Hard maximum recording length bound
                        if now - record_start_time >= self.max_record_seconds:
                            logger.info(f"Reached maximum recording limit of {self.max_record_seconds}s.")
                            break

                    except queue.Empty:
                        continue

            self._is_recording = False
            # If audio was captured and callback registered, export and notify
            if self._recorded_frames and self.on_audio_recorded:
                saved = self.export_recorded_audio()
                if saved:
                    self.on_audio_recorded(saved)

        except Exception as exc:
            logger.error(f"Audio stream error in recording loop: {exc}")
            self._is_recording = False
            if self.on_error:
                try:
                    self.on_error(str(exc))
                except Exception:
                    pass
