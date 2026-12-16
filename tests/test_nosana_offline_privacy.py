"""Offline dispatch privacy: CPU doubles only, not real RHVoice audio."""
import pytest
from app.tts import RHVoiceProvider, SynthesisResult


@pytest.mark.parametrize('language,expected', [('ru', 'aleksandr'), ('en', 'alan')])
def test_explicit_nosana_cannot_escape_selected_local_provider(tmp_path, monkeypatch, language, expected):
    from app.render import RenderService
    from app.store import ProjectStore
    from app.nosana_tts import FallbackTTSProvider
    calls = []

    class LocalOnly(RHVoiceProvider):
        def synthesize(self, **kwargs):
            calls.append(kwargs)
            return SynthesisResult(provider='rhvoice', voice=kwargs['voice'], path=kwargs['output_path'])

    def forbidden(*args, **kwargs):
        pytest.fail('A local provider must not create/use the Edge fallback chain')

    monkeypatch.setattr(FallbackTTSProvider, 'synthesize', forbidden)
    service = RenderService(ProjectStore(tmp_path/'projects'), tts_provider=LocalOnly())
    result = service._synthesize_line(text='Offline.', voice='Ryan', provider='nosana',
        project_language=language, output_path=tmp_path/'line.wav', rate=100, pitch=100, volume=100)
    assert len(calls) == 1
    assert calls[0]['voice'] == expected
    assert result['provider'] == 'rhvoice'
    assert result['voice'] == expected
    assert result['requested_provider'] == 'nosana'
    assert result['fallback_used'] is True
    assert result['fallback_reason'] == 'Nosana disabled by local/offline provider'
    assert 'model' not in result
