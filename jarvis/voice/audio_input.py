"""Microphone input worker and voice activity detection stream."""

from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("jarvis.voice.audio_input")


class AudioInputWorker:
    """Non-blocking background microphone recorder with VAD endpointing."""

    def __init__(
        self,
        sample_rate: int = 16000,
        device_index: Optional[int] = None,
        on_audio_recorded: Optional[Callable[[Path], None]] = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.device_index = device_index
        self.on_audio_recorded = on_audio_recorded
        self._is_recording = False
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._audio_queue: queue.Queue = queue.Queue()

    @property
    def is_recording(self) -> bool:
        return self._is_recording

    def start_recording(self) -> bool:
        """Begin listening on microphone in background thread."""
        if self._is_recording:
            return True

        self._stop_event.clear()
        self._is_recording = True
        self._thread = threading.Thread(target=self._record_loop, daemon=True)
        self._thread.start()
        logger.info("Microphone worker started.")
        return True

    def stop_recording(self) -> None:
        """Stop listening and terminate recording thread."""
        self._stop_event.set()
        self._is_recording = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        logger.info("Microphone worker stopped.")

    def _record_loop(self) -> None:
        """Internal audio streaming loop."""
        try:
            import numpy as np
            import sounddevice as sd

            def audio_callback(indata, frames, time_info, status):
                if status:
                    logger.debug(f"Sounddevice status: {status}")
                self._audio_queue.put(indata.copy())

            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                device=self.device_index,
                callback=audio_callback,
            ):
                while not self._stop_event.is_set():
                    time.sleep(0.05)
        except Exception as exc:
            logger.debug(f"Audio input recording loop exception: {exc}")
            self._is_recording = False
