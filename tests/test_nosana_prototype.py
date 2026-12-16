from app.models import TTSProviderName
from app.tts import default_tts_provider, FallbackTTSProvider


def test_explicit_nosana_capability_preserves_default(monkeypatch):
    monkeypatch.delenv('ACTVOICE_NOSANA_ENABLED', raising=False)
    monkeypatch.delenv('ACTVOICE_TTS_MODE', raising=False)
    assert isinstance(default_tts_provider(), FallbackTTSProvider)
    assert 'nosana' in {provider.value for provider in TTSProviderName}
