"""FFmpeg-backed audio adapters: recording decoder and WAV→MP3 encoder."""
import shutil
import subprocess


class FFmpegAudioDecoder:
    """Decode the first audio stream to mono PCM using FFmpeg."""

    def decode(self, audio: bytes) -> bytes:
        binary = shutil.which("ffmpeg")
        if not binary:
            raise RuntimeError("Audio validator ffmpeg is not installed")
        try:
            result = subprocess.run(
                [
                    binary, "-v", "error", "-nostdin", "-protocol_whitelist", "pipe",
                    "-f", "matroska", "-i", "pipe:0", "-map", "0:a:0", "-t", "121", "-vn",
                    "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1",
                ],
                input=audio,
                capture_output=True,
                timeout=10,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Audio decoding timed out") from exc
        if result.returncode:
            raise ValueError("Recording is invalid or exceeds 120 seconds")
        return result.stdout


class FFmpegMp3Encoder:
    """Convert provider WAV speech to MP3 for the interview stream."""

    def encode(self, audio: bytes) -> bytes:
        binary = shutil.which("ffmpeg")
        if not binary:
            raise RuntimeError("TTS encoder ffmpeg is not installed")
        try:
            result = subprocess.run(
                [binary, "-v", "error", "-nostdin", "-protocol_whitelist", "pipe",
                 "-f", "wav", "-i", "pipe:0", "-map", "0:a:0", "-vn",
                 "-c:a", "libmp3lame", "-b:a", "96k", "-f", "mp3", "pipe:1"],
                input=audio, capture_output=True, timeout=10,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("TTS audio encoding timed out") from exc
        if result.returncode or not result.stdout:
            raise RuntimeError("Could not encode Gemini TTS audio")
        return result.stdout
