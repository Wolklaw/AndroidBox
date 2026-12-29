"""An instance's sound on Linux, where the headless emulator can't play it itself"""
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import grpc

from androidbox import mirror, sound


class Failure(grpc.RpcError):
    def __init__(self, code):
        self.status = code

    def code(self):
        return self.status


class Call:
    """One streamAudio call: hands out its packets, then ends with an error, or waits to be cancelled"""

    def __init__(self, packets=(), error=None):
        self.packets, self.error, self.cancelled = packets, error, threading.Event()

    def __iter__(self):
        for audio in self.packets:
            yield SimpleNamespace(audio=audio)
        if self.error:
            raise Failure(self.error)
        self.cancelled.wait(5)
        raise Failure(grpc.StatusCode.CANCELLED)

    def cancel(self):
        self.cancelled.set()


class Speaker:
    def __init__(self):
        self.played, self.closed, self.heard = [], False, threading.Event()

    def play(self, pcm):
        self.played.append(pcm)
        self.heard.set()

    def close(self):
        self.closed = True


def player(*calls, speaker=None):
    remaining, asked = list(calls), []

    def stream(request, metadata):
        asked.append(request)
        return remaining.pop(0) if remaining else Call()

    speakers = []

    def open_one():
        speakers.append(speaker or Speaker())
        return speakers[-1]

    stub = SimpleNamespace(streamAudio=stream)
    return sound.InstanceSound(stub, [], open_one, retry=0.01), speakers, asked


class Playing(unittest.TestCase):
    def test_what_android_plays_reaches_the_speaker_in_order(self):
        speaker = Speaker()
        playing, _, asked = player(Call([b"one!", b"two!"]), speaker=speaker)
        self.assertTrue(speaker.heard.wait(5))
        playing.close()
        self.assertEqual(speaker.played, [b"one!", b"two!"])
        # The speaker's own format: 48 kHz, 16-bit, stereo
        self.assertEqual((asked[0].samplingRate, asked[0].channels, asked[0].format), (48000, 1, 1))

    def test_no_sound_device_is_taken_until_android_makes_a_sound(self):
        playing, speakers, _ = player(Call())
        playing.close()
        self.assertEqual(speakers, [])

    def test_closing_ends_the_stream_and_frees_the_device(self):
        call, speaker = Call([b"one!"]), Speaker()
        playing, _, _ = player(call, speaker=speaker)
        self.assertTrue(speaker.heard.wait(5))
        playing.close()
        self.assertTrue(call.cancelled.is_set())
        self.assertTrue(speaker.closed)
        self.assertFalse(playing.thread.is_alive())

    def test_a_dropped_stream_is_asked_for_again(self):
        speaker = Speaker()
        playing, _, _ = player(Call(error=grpc.StatusCode.UNAVAILABLE), Call([b"back"]), speaker=speaker)
        self.assertTrue(speaker.heard.wait(5))
        playing.close()
        self.assertEqual(speaker.played, [b"back"])

    def test_an_emulator_without_the_stream_is_left_alone(self):
        playing, _, asked = player(Call(error=grpc.StatusCode.UNIMPLEMENTED))
        playing.thread.join(5)
        self.assertFalse(playing.thread.is_alive())
        self.assertEqual(len(asked), 1)

    def test_a_pc_with_no_sound_device_gives_up_quietly(self):
        call = Call([b"one!"])
        stub = SimpleNamespace(streamAudio=lambda request, metadata: call)
        playing = sound.InstanceSound(stub, [], lambda: None, retry=0.01)
        playing.thread.join(5)
        self.assertFalse(playing.thread.is_alive())
        self.assertTrue(call.cancelled.is_set())


class Gaps(unittest.TestCase):
    def test_a_sound_after_silence_is_buffered_again_before_it_starts(self):
        # Without this the device is still running when the next sound begins, and plays it as it trickles in
        speaker = sound.GappedSpeaker.__new__(sound.GappedSpeaker)
        speaker.sdl = mock.Mock()
        speaker.device, speaker.started, speaker.level = 1, True, mirror.VOLUME_STEPS
        speaker.sdl.SDL_GetQueuedAudioSize.return_value = 0
        speaker.play(bytes(1920))
        speaker.sdl.SDL_PauseAudioDevice.assert_called_once_with(1, 1)
        self.assertFalse(speaker.started)


class Bridged(unittest.TestCase):
    def test_closing_the_bridge_stops_the_sound(self):
        from androidbox.bridge import Bridge
        channel = Bridge(1, "token")
        with mock.patch.object(sound, "InstanceSound") as made:
            channel.play_sound()
            channel.close()
        made.return_value.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
