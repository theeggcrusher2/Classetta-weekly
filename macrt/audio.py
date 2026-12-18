"""Audio backends: where the Mac's speaker goes.

Shared by the 68k and PowerPC sound paths, following ROMAW's and
Systemless's model: one protocol, several backends (host output, WAV
file, ALSA via aplay, counter for assert_audio_during, null for
headless/tests), and each backend converts the Mac's mono 8-bit samples
at RATE to its own format.  Stereo sources (the Apple Sound Chip on a
Mac II) can queue interleaved samples directly; the default downmixes
to mono.

Design notes:

- Mono samples are unsigned 8-bit at RATE samples a second; silence is
  SILENCE (0x80).  macrt's RATE (FRAME * 60 = 22,200) lines up the
  370-sample sound buffer with the 60 Hz tick, so vBufB's frame and the
  host's output stay in step.
- Each backend owns its host-format conversion and buffering: the Mac
  speaks in bursts as guest code gets the CPU, so backends buffer and
  rate-convert independently.
- Stereo sources queue interleaved samples directly; the default
  downmixes to mono, as Systemless's queue_stereo_samples does.
- The pure-Python ALSA backend pipes raw U8 PCM to aplay(1) on Linux,
  which does the low-level device work in C.  This is performant
  without any third-party C extensions.

Reference implementations:

- ROMAW sound/sound.c: C_SndPlay, C_SndNewChannel, C_SndDoCommand,
  C_SndDoImmediate, SoundDone, StartSound, StopSound, sound_callback,
  SDL audio thread with semaphore synchronization.
- Systemless audio.rs: AudioBackend trait with queue_samples /
  queue_stereo_samples / stop, cpal and NullAudioBackend backends,
  22050 Hz output rate, shared SysBeep synthesis between CPU slices.
"""

from __future__ import annotations

import subprocess
import threading
from typing import Protocol

from .m68k.sound import RATE, SILENCE, mix


class AudioBackend(Protocol):
    """Where the Mac's speaker goes: the host's sound output, a WAV
    file, the ALSA device via aplay, a counter for assert_audio_during,
    or nothing (headless/tests).

    Implementations receive mono unsigned 8-bit samples at RATE samples
    a second, silence at SILENCE (0x80).
    """

    def frame(self, samples: bytes) -> None:
        """One frame of mono unsigned 8-bit samples at RATE."""

    def queue_stereo_samples(self, samples: bytes) -> None:
        """Interleaved unsigned 8-bit stereo samples (left, right) at
        RATE."""

    def stop(self) -> None:
        """Stop output and release resources."""


class StereoDownmixMixin:
    """Default queue_stereo_samples: downmix interleaved L/R to mono,
    then call frame()."""

    def queue_stereo_samples(self, samples: bytes) -> None:
        if samples:
            mono = bytes((samples[i] + samples[i + 1]) // 2
                         for i in range(0, len(samples), 2))
            self.frame(mono)


class NullAudioBackend(StereoDownmixMixin):
    """No output: for headless runs, tests, and when no sound device
    exists.  The counter backend (survey._AudioCounter) is another
    no-audio backend that tallies instead of discarding."""

    def frame(self, samples: bytes) -> None:
        pass

    def close(self) -> None:
        pass

    def stop(self) -> None:
        """Stop output and release resources (close()'s alias)."""
        self.close()


class AlsaAudioBackend(StereoDownmixMixin):
    """Frames to the host's ALSA device, piping raw U8 PCM to aplay(1).

    Pure Python: subprocess is stdlib, aplay does the ALSA work in C.
    No third-party C extensions.  Falls back to NullAudioBackend if
    aplay is not available.
    """

    def __init__(self):
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        try:
            self._proc = subprocess.Popen(
                ["aplay", "-f", "U8", "-r", str(RATE), "-c", "1", "-"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, FileNotFoundError):
            self._proc = None

    @property
    def available(self) -> bool:
        return self._proc is not None and self._proc.stdin is not None

    def frame(self, samples: bytes) -> None:
        if not self.available:
            return
        with self._lock:
            try:
                self._proc.stdin.write(samples)  # type: ignore[union-attr]
                self._proc.stdin.flush()
            except (BrokenPipeError, OSError):
                self._proc = None

    def close(self) -> None:
        """Stop output and release resources."""
        with self._lock:
            if self._proc is not None:
                try:
                    self._proc.stdin.close()  # type: ignore[union-attr]
                except (BrokenPipeError, OSError):
                    pass
                try:
                    self._proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                self._proc = None

    def stop(self) -> None:
        """Stop output and release resources (close()'s alias)."""
        self.close()


__all__ = [
    "AlsaAudioBackend",
    "AudioBackend",
    "NullAudioBackend",
    "RATE",
    "SILENCE",
    "StereoDownmixMixin",
    "mix",
]
