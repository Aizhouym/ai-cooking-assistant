"""The rendered image, shopping statuses, and quantities refer to one recipe."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app import recipe_images
from app.main import Recipe, app, queue_recipe_images
from app.image_review import describe_image

client = TestClient(app)


def recipe_data():
    return dict(title='Tomato onion omelet',description='A simple omelet.',cuisine='American',minutes=20,servings=2,
        ingredients=[{'name':'eggs','amount':'4 large','availability':'needed'},
                     {'name':'tomatoes','amount':'200 g','availability':'needed'},
                     {'name':'onion','amount':'1 small','availability':'available'},
                     {'name':'olive oil','amount':'1 tbsp','availability':'available'}],
        steps=['Chop the tomatoes and onion.','Beat the eggs.','Cook the onion and tomatoes in olive oil, add eggs, and cook until fully set.'],
        image_prompt='A golden folded omelet with softened tomato and onion pieces.',
        calorie_components=[{'name':'eggs','kcal':288},{'name':'tomatoes','kcal':36},{'name':'onion','kcal':28},{'name':'olive oil','kcal':120}])


def test_final_recipe_controls_ingredient_statuses_and_image_spec():
    model=AsyncMock(return_value={'recipes':[recipe_data()]})
    with patch('app.main.catalog_matches',return_value=[]),patch('app.main.model_json',new=model):
        res=client.post('/api/recommend',json={'mode':'pantry','ingredients':['eggs','tomatoes'],
            'preferences':{'cuisine':'American','max_extra_ingredients':1,'equipment':['stovetop']}})
    assert res.status_code==200,res.text
    recipe=res.json()['recipes'][0]
    assert {i['name']:i['availability'] for i in recipe['ingredients']}=={
        'eggs':'available','tomatoes':'available','onion':'needed','olive oil':'pantry'}
    assert recipe['to_prepare']==['onion']
    assert recipe['calories_total']==472 and recipe['calories_per_serving']==236
    key=recipe['illustration_key']
    frozen=json.loads((recipe_images.CACHE/(key+'.spec.json')).read_text())
    assert [(i['name'],i['amount']) for i in frozen['ingredients']]==[(i['name'],i['amount']) for i in recipe['ingredients']]
    for field in ('title','cuisine','steps','servings','method','image_prompt'):
        assert frozen[field]==recipe[field]
    assert recipe['image']=={'key':key,'status':'not_started'}


def test_caption_with_an_unlisted_food_is_not_forwarded_to_the_image_model():
    data=recipe_data();data['image_prompt']='A golden omelet covered in cheddar cheese.'
    with patch('app.main.catalog_matches',return_value=[]),patch('app.main.model_json',new=AsyncMock(return_value={'recipes':[data]})):
        res=client.post('/api/recommend',json={'mode':'pantry','ingredients':['eggs','tomatoes','onion'],
            'preferences':{'cuisine':'American','max_extra_ingredients':0}})
    assert res.status_code==200,res.text
    recipe=res.json()['recipes'][0]
    assert recipe['image_prompt']==''
    frozen=json.loads((recipe_images.CACHE/(recipe['illustration_key']+'.spec.json')).read_text())
    assert frozen['image_prompt']==''


@pytest.mark.parametrize('change',[
    {'servings':4}, {'method':'bake'}, {'image_prompt':'A flat golden egg bake.'},
    {'steps':['Bake until set.']},
    {'ingredients':[{'name':'eggs','amount':'8 large'},{'name':'tomatoes','amount':'200 g'},{'name':'onion','amount':'1 small'},{'name':'olive oil','amount':'1 tbsp'}]}
])
def test_amounts_servings_steps_and_captions_cannot_reuse_another_recipe_image(change):
    original=recipe_images.ImageSpec.model_validate(recipe_data())
    changed=recipe_images.ImageSpec.model_validate({**original.model_dump(),**change})
    assert recipe_images.prepare(original)!=recipe_images.prepare(changed)


def test_server_queues_each_custom_recipe_once_with_its_frozen_key(monkeypatch):
    monkeypatch.setenv('COOK_AUTO_IMAGES','1')
    recipe=Recipe(**recipe_data())
    recipe.illustration_key=recipe_images.prepare(recipe_images.ImageSpec.model_validate(recipe.model_dump()))
    catalog=recipe.model_copy(update={'source_name':'UniTools','photo_url':'https://example.test/licensed.webp'})
    response=httpx.Response(200,json={'status':'queued','generation_cycle':1},request=httpx.Request('POST','http://127.0.0.1:8002/generate/'+recipe.illustration_key))
    post=AsyncMock(return_value=response)
    with patch('app.main.httpx.AsyncClient.post',new=post):asyncio.run(queue_recipe_images([recipe,catalog]))
    post.assert_awaited_once_with('http://127.0.0.1:8002/generate/'+recipe.illustration_key)
    assert recipe.image=={'key':recipe.illustration_key,'status':'queued','generation_cycle':1}


def test_drizzling_oil_in_a_bake_does_not_describe_egg_drop_soup():
    spec=recipe_images.ImageSpec(title='Tomato egg bake',method='bake',ingredients=[{'name':'eggs'},{'name':'tomatoes'},{'name':'oil'}],
        steps=['Drizzle oil over the tomatoes and roast.','Beat the eggs, pour over the tomatoes and bake until set.'])
    prompt,_=recipe_images.prompt_for(spec)
    assert 'fully mixed' in prompt and 'no individual whole eggs' in prompt
    assert 'broth' not in prompt and 'ribbons' not in prompt


@pytest.mark.parametrize('caption,active',[
    ('Egg flakes formed by drizzling egg into soup.',True),
    ('A stream of egg pouring into a bowl.',True),
    ('A bowl of broth with pale yellow egg flakes and softened tomato.',False),
    ('A golden egg bake in a glass baking dish.',False)])
def test_rendering_captions_describe_the_finished_dish(caption,active):
    assert recipe_images.caption_has_process(caption) is active


@pytest.mark.parametrize('foods,valid',[(['eggs','tomatoes','onion'],True),(['eggs','cheddar cheese'],False)])
def test_qwen_caption_for_existing_recipes_cannot_add_another_food(foods,valid):
    spec=recipe_images.ImageSpec.model_validate(recipe_data())
    response=httpx.Response(200,json={'choices':[{'message':{'content':json.dumps({'image_prompt':'A golden omelet.','visible_ingredients':foods})}}]},
        request=httpx.Request('POST','http://127.0.0.1:8001/v1/chat/completions'))
    with patch('app.image_review.httpx.AsyncClient.post',new=AsyncMock(return_value=response)) as model:
        if valid:assert asyncio.run(describe_image(spec))=='A golden omelet.'
        else:
            with pytest.raises(ValueError):asyncio.run(describe_image(spec))
    assert '200 g' in model.call_args.kwargs['json']['messages'][0]['content']
