from pathlib import Path
from unittest.mock import AsyncMock, patch
import json
import shutil
import hashlib
import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app, build_recipe_instruction, RecommendRequest, catalog_matches
from app.cuisines import canonical_cuisine
from app import recipe_images

client=TestClient(app)

@pytest.mark.parametrize('text,category,choice', [('some meat','meat','chicken'),('some meats','meat','beef'),('some vegetable','vegetables','carrots'),('some fish','seafood','salmon'),('some fruit','fruit','apples')])
def test_category_specific_clarification(text,category,choice):
    response=client.post('/api/analyze',data={'mode':'pantry','text':text+', tomatoes'})
    assert response.status_code==200
    body=response.json()
    assert body['visible_ingredients']==['tomatoes']
    assert body['clarification_items']==[text]
    question=body['clarification_questions'][0]
    assert question['category']==category and choice in question['options']
    if category=='meat': assert 'carrots' not in question['options']


def test_mixed_vague_groups_each_require_clarification():
    body=client.post('/api/analyze',data={'mode':'pantry','text':'some vegetables and some meat, rice'}).json()
    assert body['visible_ingredients']==['rice']
    assert [x['category'] for x in body['clarification_questions']]==['vegetables','meat']
    assert client.post('/api/recommend',json={'mode':'pantry','ingredients':['rice','some meat']}).status_code==422


@pytest.mark.parametrize('value,expected',[('Italy','Italian'),('Italian cuisine','Italian'),('Italian-inspired','Italian'),('Japanese-style','Japanese'),('USA','American'),('United States','American'),('Indian','Indian')])
def test_cuisine_aliases(value,expected):
    assert canonical_cuisine(value)==expected


def test_schema_and_cooking_guidance_follow_requested_cuisine():
    for cuisine,term in [('Italian','frittata'),('Japanese','tamagoyaki'),('Indian','bhurji'),('American','hash')]:
        prompt=build_recipe_instruction({'cuisine':cuisine,'servings':5},2)
        assert f'"cuisine": "{cuisine}"' in prompt and '"servings": 5' in prompt
        assert '"cuisine": "Chinese"' not in prompt
        assert term in prompt


def test_mapo_non_chinese_selection_is_explicit_adaptation():
    context=client.get('/api/dish-context',params={'dish_name':'Mapo tofu','cuisine':'Italy'}).json()
    assert context['origin']=='Chinese' and context['cuisine']=='Italian' and context['adapted']
    assert 'alternative' in context['note']
    generated={'recipes':[{'title':'Italian Tomato-Braised Tofu','description':'An Italian-inspired alternative to the original dish.','cuisine':'Italian-style','minutes':20,'servings':2,
        'ingredients':[{'name':'tofu','amount':'200 g'},{'name':'tomatoes','amount':'2'}],
        'steps':['Slice the tofu and tomatoes.','Simmer the tofu and tomatoes in a pan.'],
        'calorie_components':[{'name':'tofu','kcal':150},{'name':'tomatoes','kcal':44}]}]}
    model=AsyncMock(return_value=generated)
    with patch('app.main.catalog_matches',return_value=[]),patch('app.main.model_json',new=model):
        response=client.post('/api/recommend',json={'mode':'dish','dish_name':'Mapo tofu','preferences':{'cuisine':'Italian'}})
    assert response.status_code==200,response.text
    assert response.json()['trace']['adapted']
    assert response.json()['recipes'][0]['cuisine']=='Italian'
    assert response.json()['warnings'] and 'adaptation' in response.json()['warnings'][0]
    prompt=model.call_args.args[1][0]['text']
    assert 'original dish belongs to a different cuisine' in prompt


def test_american_label_does_not_make_chinese_stir_fry_american():
    generated={'recipes':[{'title':'American Tomato Egg Stir-fry','description':'A quick dish','cuisine':'American','minutes':15,'servings':2,
        'ingredients':[{'name':'tomatoes','amount':'2'},{'name':'eggs','amount':'2'}],
        'steps':['Slice the tomatoes and beat the eggs.','Cook in a dry pan.']} ]}
    with patch('app.main.catalog_matches',return_value=[]),patch('app.main.model_json',new=AsyncMock(return_value=generated)):
        response=client.post('/api/recommend',json={'mode':'pantry','ingredients':['tomatoes','eggs'],'preferences':{'cuisine':'American'}})
    assert response.status_code==422
    assert 'American' in response.json()['detail']


def image_spec(title='Tomato tofu soup'):
    return {'title':title,'cuisine':'Chinese','ingredients':[{'name':'tomatoes'},{'name':'tofu'}],'steps':['Slice the tomatoes and tofu.','Simmer in water.']}


def test_each_recipe_gets_its_own_image_and_cache_reuses_exact_spec():
    soup=client.post('/api/recipe-images/prepare',json=image_spec()).json()
    skewer=client.post('/api/recipe-images/prepare',json=image_spec('Tomato tofu skewers')).json()
    assert soup['key']!=skewer['key']
    assert soup['status']=='not_started'
    assert client.post('/api/recipe-images/prepare',json=image_spec()).json()['key']==soup['key']
    assert client.get('/api/recipe-images/'+soup['key']).status_code==404
    source=Path(__file__).resolve().parents[1]/'web/assets/recipe-tomato-egg.webp'
    shutil.copy(source,recipe_images.CACHE/(soup['key']+'.webp'))
    # A file's presence alone does not bind that image to this recipe.
    assert client.get('/api/recipe-images/'+soup['key']).status_code==404
    recipe_images.write_json(recipe_images.CACHE/(soup['key']+'.status.json'),{
        'status':'ready','publication':{'policy':'always-illustrate-v1',
        'image_sha256':hashlib.sha256(source.read_bytes()).hexdigest()}})
    status=client.get('/api/recipe-images/'+soup['key']+'/status').json()
    assert status['status']=='ready'
    image=client.get(status['url'])
    assert image.status_code==200 and image.headers['content-type']=='image/webp'
    # Another card cannot accidentally inherit the published image or its URL.
    assert client.get('/api/recipe-images/'+skewer['key']+'/status').json()['status']=='not_started'
    assert client.get('/api/recipe-images/'+skewer['key']).status_code==404


def test_image_path_and_unknown_spec_cannot_be_rendered():
    assert client.post('/api/recipe-images/not-a-key/generate').status_code==404
    assert client.post('/api/recipe-images/'+'a'*32+'/generate').status_code==404


def test_generated_image_prompt_uses_the_exact_recipe_and_no_extra_foods():
    prompt,negative=recipe_images.prompt_for(recipe_images.ImageSpec.model_validate(image_spec()))
    assert 'tomatoes; tofu' in prompt and 'bowl of liquid soup' in prompt
    assert 'Use only the listed foods' in prompt and 'no extra garnish' in prompt


def test_seasonings_do_not_consume_main_ingredient_budget():
    from app.ingredients import PANTRY_STAPLES, ingredient_key
    for name in ['turmeric','garam masala','chili powder','garlic','ginger']:
        assert ingredient_key(name) in PANTRY_STAPLES
    assert ingredient_key('carrots') not in PANTRY_STAPLES
    assert ingredient_key('tofu') not in PANTRY_STAPLES


def test_step_synonyms_are_not_phantom_main_ingredients():
    from app.main import unlisted_food_in_text
    assert not unlisted_food_in_text('Heat vegetable oil in a pan.','cooking oil')
    assert not unlisted_food_in_text('Slice the spring onions.','scallions')
    assert unlisted_food_in_text('Add carrots to the pan.','eggs and tomatoes')


def test_image_prompt_describes_food_instead_of_a_bowl_of_spices():
    spec=recipe_images.ImageSpec(title='Tofu Bhurji',cuisine='Indian',ingredients=[{'name':n} for n in ['firm tofu','onion','turmeric','cumin','ginger','garlic','oil']],steps=['Crumble the tofu and cook with the onion and spices.'],image_prompt='A plate of moist cooked tofu crumbles with softened onion.')
    prompt,negative=recipe_images.prompt_for(spec)
    assert 'moist cooked tofu crumbles with softened onion' in prompt
    assert 'Indian dish: Tofu Bhurji' in prompt
    assert 'raw ingredient display' in prompt and 'no extra garnish' in prompt
