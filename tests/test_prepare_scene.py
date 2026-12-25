import asyncio

import pytest

from app.auth import AgentAuthStore
from app.mcp_server import create_mcp_server
from app.store import ProjectStore


def test_prepare_without_charging_or_writing(tmp_path, monkeypatch):
    monkeypatch.delenv('ACTVOICE_NOSANA_ENABLED', raising=False)
    store = ProjectStore(tmp_path/'projects', tmp_path/'store.db')
    auth = AgentAuthStore(tmp_path/'auth.json', tmp_path/'auth.db')
    server = create_mcp_server(store, auth)

    async def run():
        for mode in ('edge', 'rhvoice', 'nosana', 'chutes'):
            _, result = await server.call_tool('prepare_scene', {
                'mode': mode, 'language': 'ru', 'lines': ['Ryan: Слышишь?', 'Vivian: Да.'],
            })
            assert result['mode'] == mode
            assert result['requires_separate_payment_approval'] is (mode in ('nosana', 'chutes'))
            assert result['script'] == 'Ryan: Слышишь?\nVivian: Да.'
        for change in ({'mode':'auto'}, {'lines':['Ryan: X\nVivian: Y']}, {'language':'xx'}):
            with pytest.raises(Exception, match='Invalid'):
                await server.call_tool('prepare_scene', dict({'mode':'edge','lines':['Ryan: Hi']}, **change))
    asyncio.run(run())
    assert not list((tmp_path/'projects').iterdir())


def test_prepare_long_chutes_scene_is_unpaid_and_transparent(tmp_path):
    store = ProjectStore(tmp_path/'projects', tmp_path/'store.db')
    auth = AgentAuthStore(tmp_path/'auth.json', tmp_path/'auth.db')
    server = create_mcp_server(store, auth)
    async def run():
        _, result = await server.call_tool('prepare_scene', {
            'mode': 'chutes', 'language': 'en', 'lines': ['Ryan: x'] * 64})
        assert result['requests'] == 64
        assert result['tariff']['kind'] == 'estimate'
        assert result['tariff']['total_usd'] is None
        assert result['requires_separate_payment_approval']
        for mode in ('edge', 'rhvoice', 'nosana'):
            with pytest.raises(Exception, match='Invalid'):
                await server.call_tool('prepare_scene', {'mode': mode, 'lines': ['Ryan: x'] * 9})
    asyncio.run(run())
    assert not list((tmp_path/'projects').iterdir())
