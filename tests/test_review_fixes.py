"""Regression cases from the November 2 review; no model required."""
import asyncio
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.jobs import JobStore
from app.main import (app, Analysis, Recipe, RecipeBatch, RecommendRequest,
                      cooking_method, near_duplicate, catalog_matches, ingredient_key)

client = TestClient(app)


def recipe(title='Tomato egg stir-fry', **extra):
    return Recipe(title=title, description='A quick meal', cuisine='Chinese', servings=2, minutes=15,
                  ingredients=[{'name': 'tomatoes', 'amount': '2'}, {'name': 'eggs', 'amount': '2'}],
                  steps=['Slice the tomatoes and beat the eggs.', 'Cook in a dry pan.'], **extra)


@pytest.mark.parametrize('servings', [0, 13, None, '', 1.5])
def test_invalid_servings_rejected_with_field_and_trace(servings):
    with patch('app.main.model_json', new=AsyncMock()) as model:
        response = client.post('/api/recommend', json={'mode': 'pantry', 'ingredients': ['tomatoes'], 'preferences': {'servings': servings}})
    assert response.status_code == 422
    assert response.json()['request_id'] == response.headers['X-Request-ID']
    assert any(item['field'] == 'preferences.servings' for item in response.json()['fields'])
    model.assert_not_awaited()


def test_vague_vegetables_trigger_clarification_without_inventing_inventory():
    response = client.post('/api/analyze', data={'mode': 'pantry', 'text': 'some vegetables, eggs'})
    assert response.json()['visible_ingredients'] == ['eggs']
    assert response.json()['clarification_items'] == ['some vegetables']
    response = client.post('/api/recommend', json={'mode': 'pantry', 'ingredients': ['some vegetables']})
    assert response.status_code == 422
    assert 'specific' in response.json()['detail']


def test_dish_name_can_be_confirmed_without_a_photo_or_model():
    response = client.post('/api/analyze', data={'mode': 'dish', 'dish_name': 'Mapo tofu', 'text': 'tofu'})
    assert response.status_code == 200
    assert response.json()['dish_candidates'][0]['name'] == 'Mapo tofu'
    assert response.json()['visible_ingredients'] == ['tofu']


def test_scramble_and_stir_fry_are_deduplicated_but_steam_is_distinct():
    stir = recipe()
    scrambled = recipe('Tomato Egg Scramble')
    steamed = recipe('Steamed Tomato Eggs')
    assert near_duplicate(stir, scrambled)
    assert not near_duplicate(stir, steamed)
    assert cooking_method(steamed) == 'steam'


def test_zero_shopping_limit_filters_ai_and_catalog():
    request = RecommendRequest(mode='pantry', ingredients=['tomatoes', 'eggs'], preferences={'max_extra_ingredients': 0})
    assert all(not r.to_prepare for r in catalog_matches(request, {'tomato', 'egg'}))
    generated = recipe().model_dump()
    generated['ingredients'].append({'name': 'carrots', 'amount': '1'})
    with patch('app.main.catalog_matches', return_value=[]), patch('app.main.model_json', new=AsyncMock(return_value={'recipes': [generated]})):
        response = client.post('/api/recommend', json=request.model_dump())
    assert response.status_code == 422


def test_vegan_result_has_no_egg_available_and_untrusted_image_is_removed():
    generated = {'recipes': [{'title': 'Tomato tofu soup', 'description': 'A simple soup', 'cuisine': 'Chinese',
                             'servings': 2, 'minutes': 15, 'ingredients': [{'name': 'tomatoes', 'amount': '2'}, {'name': 'tofu', 'amount': '200 g'}],
                             'steps': ['Slice the tomatoes and tofu.', 'Simmer the tomatoes and tofu.'],
                             'photo_url': 'https://example.com/omelet.jpg', 'source_name': 'UniTools',
                             'calorie_components': [{'name': 'tomatoes', 'kcal': 44}, {'name': 'tofu', 'kcal': 150}]}]}
    with patch('app.main.catalog_matches', return_value=[]), patch('app.main.model_json', new=AsyncMock(return_value=generated)):
        response = client.post('/api/recommend', json={'mode': 'pantry', 'ingredients': ['tomatoes', 'eggs'], 'preferences': {'diet': 'vegan'}})
    assert response.status_code == 200
    result = response.json()['recipes'][0]
    assert result['available'] == ['tomatoes']
    assert result['to_prepare'] == ['tofu']
    assert result['photo_url'] == ''
    assert result['source_name'] == 'Cook Tonight AI'


def test_no_steamer_means_no_steamed_recipes():
    generated = recipe('Steamed Tomato Eggs').model_dump()
    generated['steps'] = ['Beat the eggs and add the tomatoes.', 'Steam in a steamer.']
    with patch('app.main.catalog_matches', return_value=[]), patch('app.main.model_json', new=AsyncMock(return_value={'recipes': [generated]})):
        response = client.post('/api/recommend', json={'mode': 'pantry', 'ingredients': ['tomatoes', 'eggs'], 'preferences': {'equipment': ['stovetop']}})
    assert response.status_code == 422


def test_model_offline_error_preserves_reason_and_request_number():
    with patch('app.main.catalog_matches', return_value=[]), patch('app.main.model_json', new=AsyncMock(side_effect=HTTPException(503, 'Qwen is unavailable; retry when ready.'))):
        response = client.post('/api/recommend', json={'mode': 'pantry', 'ingredients': ['eggs']})
    assert response.status_code == 503
    assert 'Qwen is unavailable' in response.json()['detail']
    assert response.json()['request_id']


def test_durable_tasks_idempotency_isolation_cancel_and_restart(tmp_path):
    async def run():
        store = JobStore(tmp_path / 'jobs.sqlite3')
        started = asyncio.Event()
        async def slow(payload):
            started.set()
            await asyncio.sleep(60)
            return RecipeBatch(recipes=[recipe()])
        store.start(slow, RecommendRequest)
        payload = RecommendRequest(mode='pantry', ingredients=['tomatoes', 'eggs'])
        key = str(uuid.uuid4())
        job = store.create('owner-a', key, payload)
        assert store.create('owner-a', key, payload)['id'] == job['id']
        with pytest.raises(HTTPException) as error:
            store.get(job['id'], 'owner-b')
        assert error.value.status_code == 404
        await asyncio.wait_for(started.wait(), 2)
        assert store.get(job['id'], 'owner-a')['status'] == 'running'
        # Process shutdown leaves an interrupted request resumable in SQLite.
        await store.stop()
        resumed = JobStore(store.path)
        resumed.start(AsyncMock(return_value=RecipeBatch(recipes=[recipe()])), RecommendRequest)
        for _ in range(50):
            await asyncio.sleep(.01)
            if resumed.get(job['id'], 'owner-a')['status'] == 'succeeded': break
        saved = resumed.get(job['id'], 'owner-a')
        assert saved['result']['recipes'][0]['title'] == 'Tomato egg stir-fry'
        await resumed.stop()
        # Cancellation survives restart and never exposes a result.
        cancelled = JobStore(store.path)
        cancelled.start(slow, RecommendRequest)
        other = cancelled.create('owner-a', str(uuid.uuid4()), payload)
        assert cancelled.cancel(other['id'], 'owner-a')['status'] == 'cancelled'
        await cancelled.stop()
        assert JobStore(store.path).get(other['id'], 'owner-a')['status'] == 'cancelled'
    asyncio.run(run())


def test_task_failure_is_saved_with_code_and_reason(tmp_path):
    async def run():
        store = JobStore(tmp_path / 'jobs.sqlite3')
        store.start(AsyncMock(side_effect=HTTPException(504, 'Model timeout; retry.')), RecommendRequest)
        job = store.create('owner', str(uuid.uuid4()), RecommendRequest(mode='pantry', ingredients=['eggs']))
        for _ in range(50):
            await asyncio.sleep(.01)
            if store.get(job['id'], 'owner')['status'] == 'failed': break
        saved = store.get(job['id'], 'owner')
        assert saved['error'] == {'status': 504, 'detail': 'Model timeout; retry.', 'request_id': job['id']}
        await store.stop()
    asyncio.run(run())
