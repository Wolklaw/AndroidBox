"""An instance's sound, played on the PC.

Android runs without the emulator's window, and on Linux the emulator Google builds for that has no sound output at
all: it logs "Could not init `pa' audio driver" and stays silent. It does offer what Android plays over the control
channel, so Androidbox plays that itself. The Windows emulator has its own sound and needs none of this.
"""
import os
import threading

import grpc

from . import mirror
from .proto import emulator_controller_pb2 as pb

# Seconds before asking again after the stream drops, such as while a saved state loads
RETRY = 1


class GappedSpeaker(mirror.Speaker):
    """The emulator sends nothing while Android is quiet, so the device runs dry between sounds. Left running it
    would play the next one as it trickles in, and crackle: stop it, and buffer the start of that sound again"""

    def play(self, pcm):
        if self.started and not self.sdl.SDL_GetQueuedAudioSize(self.device):
            self.sdl.SDL_PauseAudioDevice(self.device, 1)
            self.started = False
        super().play(pcm)


def open_speaker():
    # What the PC's volume mixer calls the stream
    os.environ.setdefault("SDL_AUDIO_DEVICE_APP_NAME", "Androidbox")
    os.environ.setdefault("SDL_APP_NAME", "Androidbox")
    try:
        return GappedSpeaker()
    except Exception:
        # No sound device or no SDL
        return None


class InstanceSound:
    def __init__(self, stub, metadata, speaker=open_speaker, retry=RETRY):
        self.stub, self.metadata, self.open_speaker, self.retry = stub, metadata, speaker, retry
        self.call = None
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.play, daemon=True)
        self.thread.start()

    def play(self):
        wanted = pb.AudioFormat(samplingRate=mirror.AUDIO_RATE, channels=pb.AudioFormat.Stereo,
                                format=pb.AudioFormat.AUD_FMT_S16)
        speaker = None
        try:
            while not self.stopped.is_set():
                try:
                    with self.lock:
                        if self.stopped.is_set():
                            return
                        self.call = self.stub.streamAudio(wanted, metadata=self.metadata)
                    for packet in self.call:
                        if not speaker:
                            # Not before the first sound, so a quiet Android doesn't hold the sound device
                            speaker = self.open_speaker()
                            if not speaker:
                                self.call.cancel()
                                return
                        speaker.play(packet.audio)
                except grpc.RpcError as error:
                    if error.code() == grpc.StatusCode.UNIMPLEMENTED:
                        return
                except ValueError:
                    # The channel was closed under us
                    return
                self.stopped.wait(self.retry)
        finally:
            if speaker:
                speaker.close()

    def close(self):
        with self.lock:
            self.stopped.set()
            if self.call:
                self.call.cancel()
        self.thread.join(2)
