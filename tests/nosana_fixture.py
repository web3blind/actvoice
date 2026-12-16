"""Synthetic CPU engines only: never model/GPU proof."""
import io
import time
import wave


class FixtureEngine:
    provenance = 'fixture'

    def warmup(self):
        pass

    def synthesize(self, request):
        stream = io.BytesIO()
        with wave.open(stream, 'wb') as wav:
            wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\x00\x01' * 4800)
        return stream.getvalue()


class SlowEngine(FixtureEngine):
    def synthesize(self, request):
        time.sleep(10)
        return super().synthesize(request)
