"""Regression cases from the final review; model calls are controlled here."""
import asyncio
import hashlib
import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app, Recipe, Preferences, catalog_matches, RecommendRequest
from app.recipe_quality import consistency_issues, taste_conflict
from app import recipe_images
from app.image_review import ImageReview

client = TestClient(app)


def dish(**updates):
    value = dict(title='Tomato egg skillet', description='A simple dish', cuisine='Chinese', minutes=15,
                 servings=2, ingredients=[{'name':'tomatoes','amount':'2'},{'name':'eggs','amount':'2'}],
                 steps=['Slice the tomatoes and beat the eggs.','Cook the tomatoes and eggs in a dry pan.'])
    value.update(updates)
    return Recipe(**value)


@pytest.mark.parametrize('value',[0,-1,13,1.5,True,False,None,'', '2'])
@pytest.mark.parametrize('endpoint',['/api/tasks','/api/recommend'])
def test_invalid_servings_never_creates_a_task_or_calls_model(value,endpoint):
    with patch('app.main.jobs.create') as create, patch('app.main.model_json',new=AsyncMock()) as model:
        r=client.post(endpoint,json={'mode':'pantry','ingredients':['eggs'],'preferences':{'servings':value}})
    assert r.status_code==422
    assert r.json()['detail']=='Servings must be a whole number from 1 to 12.'
    assert r.json()['fields'][0]['field']=='preferences.servings'
    model.assert_not_awaited();create.assert_not_called()


@pytest.mark.parametrize('field,value',[('max_minutes',0),('max_minutes',1.5),('max_minutes',True),('max_extra_ingredients',-1),('max_extra_ingredients',6),('max_extra_ingredients',False)])
def test_other_invalid_preferences_are_rejected_before_generation(field,value):
    with patch('app.main.model_json',new=AsyncMock()) as model:
        r=client.post('/api/recommend',json={'mode':'pantry','ingredients':['eggs'],'preferences':{field:value}})
    assert r.status_code==422 and r.json()['fields'][0]['field']=='preferences.'+field
    model.assert_not_awaited()


def test_repeated_steps_and_prepared_egg_are_rejected():
    assert 'repeated_steps' in consistency_issues(dish(steps=['Beat the eggs.','Beat the eggs.']),Preferences())
    cooked=dish(title='Bibimbap',ingredients=[{'name':'fried egg','amount':'1'},{'name':'rice','amount':'1 cup'}],
                steps=['Put the rice and fried egg in a bowl.','Fry another egg and add it.'])
    assert 'prepared_ingredient_recooked' in consistency_issues(cooked,Preferences())
    cooked.steps=['Warm the rice.','Place the fried egg on the rice.']
    assert not consistency_issues(cooked,Preferences())
    cooked.steps=['Fry the rice and add the fried egg.','Serve the rice in a bowl.']
    assert not consistency_issues(cooked,Preferences())


def test_raw_eggs_are_cooked_once_then_assembled():
    r=dish(steps=['Fry the eggs in the pan.','Put the cooked eggs on the tomatoes.'])
    assert not consistency_issues(r,Preferences())
    r.steps.append('Fry another egg in the pan.')
    assert 'repeated_egg_cooking' in consistency_issues(r,Preferences())


def test_step_cannot_use_more_eggs_than_the_ingredient_list():
    r=dish(steps=['Beat 4 large eggs.','Cook the eggs and tomatoes.'])
    assert 'egg_quantity_conflict' in consistency_issues(r,Preferences())
    r.steps[0]='Beat 2 large eggs.'
    assert not consistency_issues(r,Preferences())


def test_oil_allocations_cannot_exceed_the_ingredient_list():
    r=dish(ingredients=[{'name':'canola oil','amount':'2 tbsp'},{'name':'sesame oil','amount':'1 tsp'}],
           steps=['Heat 1 tbsp canola oil.','Use the remaining 1 tbsp canola oil.','Add 1 tsp canola oil and 1 tsp sesame oil.','Drizzle the remaining 1 tsp sesame oil.'])
    assert 'pantry_quantity_conflict' in consistency_issues(r,Preferences())
    r.ingredients[0].amount='2 tbsp';r.ingredients[1].amount='1 tsp'
    r.steps=['Heat 1 tbsp canola oil.','Use the remaining 1 tbsp canola oil.','Drizzle 1 tsp sesame oil.']
    assert not consistency_issues(r,Preferences())


def test_fractional_seasoning_allocations_are_checked():
    r=dish(ingredients=[{'name':'soy sauce','amount':'1 tbsp'}],steps=['Add 2 tsp soy sauce.','Add 2 tsp soy sauce.'])
    assert 'pantry_quantity_conflict' in consistency_issues(r,Preferences())
    r.steps=['Add 1/2 tbsp soy sauce.','Add the remaining 1/2 tbsp soy sauce.']
    assert not consistency_issues(r,Preferences())


@pytest.mark.parametrize('heat',['black pepper','white pepper','chili flakes','hot sauce','gochujang'])
def test_mild_rejects_hot_ingredients_and_optional_spicy_tips(heat):
    mild=Preferences(taste='mild')
    assert taste_conflict(dish(tips=f'Finish with {heat}.'),mild)
    assert not taste_conflict(dish(tips='Skip black pepper.'),mild)
    assert not taste_conflict(dish(tips='Add sweet bell pepper.'),mild)
    assert not taste_conflict(dish(tips=f'Add {heat}.'),Preferences(taste='spicy'))


def test_failed_consistency_gets_a_specific_repair_then_returns_only_corrected_recipe():
    bad=dish(steps=['Beat the eggs.','Beat the eggs.']).model_dump()
    good=dish().model_dump()
    model=AsyncMock(side_effect=[{'recipes':[bad]},{'recipes':[good]}])
    with patch('app.main.catalog_matches',return_value=[]),patch('app.main.model_json',new=model):
        r=client.post('/api/recommend',json={'mode':'pantry','ingredients':['tomatoes','eggs']})
    assert r.status_code==200,r.text
    assert r.json()['trace']['rejected_ai']['repeated_steps']==1
    assert 'Give each action once' in model.call_args.args[1][0]['text']
    assert r.json()['recipes'][0]['consistency_checks']


def test_catalog_also_respects_mild():
    request=RecommendRequest(mode='pantry',ingredients=['tomatoes','eggs'],preferences={'taste':'mild'})
    assert all(not taste_conflict(r,request.preferences) for r in catalog_matches(request,{'tomato','egg'}))


def test_image_review_requires_all_checks_and_high_confidence():
    data=dict(matches_dish=True,main_ingredients_match=True,cooking_method_match=True,appearance_match=True,confidence=.96,reason='Visible cooked egg curds with tomatoes.')
    assert ImageReview(**data).accepted
    for field in ['matches_dish','main_ingredients_match','cooking_method_match','appearance_match']:
        assert not ImageReview(**{**data,field:False}).accepted
    assert not ImageReview(**{**data,'confidence':.7}).accepted
    with pytest.raises(Exception): ImageReview(**{**data,'matches_dish':'true'})


def test_untracked_or_modified_image_cannot_be_served():
    spec=recipe_images.ImageSpec(title='Tomato egg stir-fry',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Stir-fry the eggs and tomatoes.'])
    key=recipe_images.prepare(spec);path=recipe_images.CACHE/(key+'.webp');path.write_bytes(b'old image')
    assert client.get('/api/recipe-images/'+key).status_code==404
    recipe_images.write_json(recipe_images.CACHE/(key+'.status.json'),{'status':'ready','review':{
        'version':recipe_images.REVIEW_VERSION,'accepted':True,'image_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}})
    assert recipe_images.status(key)['status']=='ready'
    path.write_bytes(b'changed image')
    assert client.get('/api/recipe-images/'+key).status_code==404


def test_recipe_publication_does_not_require_a_positive_appearance_review():
    spec=recipe_images.ImageSpec(title='Tomato frittata',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Bake the eggs and tomatoes.'])
    key=recipe_images.prepare(spec)
    path=recipe_images.CACHE/(key+'.webp');path.write_bytes(b'generated illustration')
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    recipe_images.write_json(recipe_images.CACHE/(key+'.status.json'),{
        'status':'ready',
        'publication':{'policy':'always-illustrate-v1','image_sha256':digest},
        'review':{'version':recipe_images.REVIEW_VERSION,'accepted':False,'confidence':.8}})
    image_status=recipe_images.status(key)
    assert image_status['status']=='ready'
    assert client.get(image_status['url']).content==b'generated illustration'
    assert 'AI' in image_status['label'] and 'appearance checked' not in image_status['label']
    # Publication permits an imperfect generated photo, not arbitrary replacement bytes.
    path.write_bytes(b'replaced illustration')
    assert client.get('/api/recipe-images/'+key).status_code==404


def test_previously_reviewed_photo_survives_the_display_policy_change():
    spec=recipe_images.ImageSpec(title='Tomato omelet',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Cook the omelet.'])
    key=recipe_images.prepare(spec)
    path=recipe_images.CACHE/(key+'.webp');path.write_bytes(b'legacy image')
    recipe_images.write_json(recipe_images.CACHE/(key+'.status.json'),{'status':'ready','review':{
        'version':recipe_images.REVIEW_VERSION-1,'accepted':True,'image_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}})
    assert recipe_images.status(key)['status']=='ready'
    assert client.get('/api/recipe-images/'+key).content==b'legacy image'


def test_imperfect_generated_image_stays_visible_after_bounded_improvements(monkeypatch):
    from app import image_worker
    spec=recipe_images.ImageSpec(title='Tomato egg stir-fry',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Stir-fry the eggs and tomatoes.'])
    key=recipe_images.prepare(spec)
    monkeypatch.setattr(image_worker,'CACHE',recipe_images.CACHE)
    def generate(key,attempt,cycle,caption):
        p=recipe_images.CACHE/(key+'.candidate.webp');p.write_bytes(b'wrong yellow balls');return p
    reject=ImageReview(matches_dish=False,main_ingredients_match=False,cooking_method_match=False,appearance_match=False,confidence=.99,reason='Smooth yellow ball, not cooked egg curds.')
    async def run():
        monkeypatch.setattr(image_worker,'lock',asyncio.Lock())
        captions=AsyncMock(side_effect=['Cooked eggs and tomatoes.','Golden cooked egg curds with tomato.','Small cooked egg curds with soft tomatoes.'])
        with patch.object(image_worker,'describe_image',new=captions),patch.object(image_worker,'generate',side_effect=generate) as gen,patch.object(image_worker,'review_image',new=AsyncMock(return_value=reject)):
            await image_worker.run(key)
            assert gen.call_count==3
            assert [call.args[3] for call in gen.call_args_list]==[
                'Cooked eggs and tomatoes.','Golden cooked egg curds with tomato.','Small cooked egg curds with soft tomatoes.']
            assert captions.call_args_list[1].args[1]==reject.reason
            # A rejection describes the WRONG image. Only Qwen's corrected, positive
            # description is sent to the renderer, never that rejected appearance.
            rendered=json.loads((recipe_images.CACHE/(key+'.render.json')).read_text())
            assert reject.reason not in rendered['prompt']
    asyncio.run(run())
    image_status=recipe_images.status(key)
    assert image_status['status']=='ready'
    assert image_status['publication']['policy']=='always-illustrate-v1'
    assert image_status['publication']['image_sha256']==hashlib.sha256(b'wrong yellow balls').hexdigest()
    assert client.get(image_status['url']).content==b'wrong yellow balls'
    assert len(image_status['attempts'])==3
    assert not list(recipe_images.CACHE.glob('*.candidate.webp'))


def test_first_generated_image_is_visible_while_appearance_review_is_pending(monkeypatch):
    from app import image_worker
    spec=recipe_images.ImageSpec(title='Tomato frittata',image_prompt='A baked tomato frittata.',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Bake the beaten eggs with tomatoes.'])
    key=recipe_images.prepare(spec)
    monkeypatch.setattr(image_worker,'CACHE',recipe_images.CACHE)
    def generate(key,attempt,cycle,caption):
        p=recipe_images.CACHE/(key+'.candidate.webp');p.write_bytes(b'first rendered photo');return p
    accepted=ImageReview(matches_dish=True,main_ingredients_match=True,cooking_method_match=True,appearance_match=True,confidence=.95,reason='Matches.')
    async def run():
        monkeypatch.setattr(image_worker,'lock',asyncio.Lock())
        reviewing=asyncio.Event();finish_review=asyncio.Event()
        async def review(spec,path):
            reviewing.set()
            await finish_review.wait()
            return accepted
        with patch.object(image_worker,'generate',side_effect=generate),patch.object(image_worker,'review_image',side_effect=review):
            task=asyncio.create_task(image_worker.run(key))
            try:
                await asyncio.wait_for(reviewing.wait(),timeout=2)
                image_status=recipe_images.status(key)
                assert image_status['status']=='ready'
                response=client.get(image_status['url'])
                assert response.status_code==200 and response.content==b'first rendered photo'
                assert not task.done()
            finally:
                finish_review.set()
                await asyncio.wait_for(task,timeout=2)
    asyncio.run(run())


def test_review_service_failure_keeps_the_generated_image_available(monkeypatch):
    from app import image_worker
    spec=recipe_images.ImageSpec(title='Tomato scramble',image_prompt='Cooked tomato and egg curds.',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Scramble the eggs and tomatoes.'])
    key=recipe_images.prepare(spec)
    monkeypatch.setattr(image_worker,'CACHE',recipe_images.CACHE)
    def generate(key,attempt,cycle,caption):
        p=recipe_images.CACHE/(key+'.candidate.webp');p.write_bytes(b'photo despite review outage');return p
    async def run():
        monkeypatch.setattr(image_worker,'lock',asyncio.Lock())
        with patch.object(image_worker,'generate',side_effect=generate) as gen,patch.object(image_worker,'review_image',new=AsyncMock(side_effect=RuntimeError('Review service unavailable'))):
            await image_worker.run(key)
            assert 1<=gen.call_count<=3
    asyncio.run(run())
    image_status=recipe_images.status(key)
    assert image_status['status']=='ready'
    assert client.get(image_status['url']).content==b'photo despite review outage'


def test_later_render_failure_cannot_remove_the_first_published_image(monkeypatch):
    from app import image_worker
    spec=recipe_images.ImageSpec(title='Tomato egg soup',image_prompt='Egg flakes in tomato broth.',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Simmer tomatoes and drizzle beaten eggs into the broth.'])
    key=recipe_images.prepare(spec)
    monkeypatch.setattr(image_worker,'CACHE',recipe_images.CACHE)
    def generate(key,attempt,cycle,caption):
        if attempt:
            raise RuntimeError('GPU rendering interrupted')
        p=recipe_images.CACHE/(key+'.candidate.webp');p.write_bytes(b'first usable image');return p
    reject=ImageReview(matches_dish=False,main_ingredients_match=True,cooking_method_match=False,appearance_match=False,confidence=.9,reason='Needs finer egg flakes.')
    async def run():
        monkeypatch.setattr(image_worker,'lock',asyncio.Lock())
        with patch.object(image_worker,'generate',side_effect=generate),patch.object(image_worker,'describe_image',new=AsyncMock(return_value='Fine egg flakes in tomato broth.')),patch.object(image_worker,'review_image',new=AsyncMock(return_value=reject)):
            await image_worker.run(key)
    asyncio.run(run())
    image_status=recipe_images.status(key)
    assert image_status['status']=='ready'
    assert client.get(image_status['url']).content==b'first usable image'
    assert not list(recipe_images.CACHE.glob('*.candidate.webp'))


def test_background_improvements_keep_the_most_matching_photo(monkeypatch):
    from app import image_worker
    spec=recipe_images.ImageSpec(title='Tomato frittata',image_prompt='A baked tomato frittata.',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Bake the beaten eggs with tomatoes.'])
    key=recipe_images.prepare(spec)
    monkeypatch.setattr(image_worker,'CACHE',recipe_images.CACHE)
    def generate(key,attempt,cycle,caption):
        p=recipe_images.CACHE/(key+'.candidate.webp');p.write_bytes(f'photo {attempt+1}'.encode());return p
    reviews=[
        ImageReview(matches_dish=False,main_ingredients_match=False,cooking_method_match=False,appearance_match=False,confidence=.99,reason='Wrong preparation.'),
        ImageReview(matches_dish=True,main_ingredients_match=True,cooking_method_match=True,appearance_match=False,confidence=.9,reason='Matches recipe, minor appearance problem.'),
        ImageReview(matches_dish=False,main_ingredients_match=True,cooking_method_match=False,appearance_match=False,confidence=.9,reason='Wrong cooking method.')]
    async def run():
        monkeypatch.setattr(image_worker,'lock',asyncio.Lock())
        with patch.object(image_worker,'generate',side_effect=generate),patch.object(image_worker,'describe_image',new=AsyncMock(return_value='A cooked tomato frittata.')),patch.object(image_worker,'review_image',new=AsyncMock(side_effect=reviews)):
            await image_worker.run(key)
    asyncio.run(run())
    image_status=recipe_images.status(key)
    assert image_status['status']=='ready'
    assert client.get(image_status['url']).content==b'photo 2'


def test_manual_image_retry_gets_a_new_seed_cycle(monkeypatch):
    from app import image_worker
    spec=recipe_images.ImageSpec(title='Tomato egg soup',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Simmer tomatoes and drizzle in beaten egg.'])
    key=recipe_images.prepare(spec)
    monkeypatch.setattr(image_worker,'CACHE',recipe_images.CACHE)
    monkeypatch.setattr(image_worker,'pending',{})
    reject=ImageReview(matches_dish=False,main_ingredients_match=False,cooking_method_match=False,appearance_match=False,confidence=.99,reason='Not soup.')
    seen=[]
    def generate(key,attempt,cycle,caption):
        seen.append((cycle,attempt));p=recipe_images.CACHE/(key+'.candidate.webp');p.write_bytes(b'candidate');return p
    async def run():
        monkeypatch.setattr(image_worker,'lock',asyncio.Lock())
        with patch.object(image_worker,'describe_image',new=AsyncMock(return_value='Egg ribbons and tomato in broth.')),patch.object(image_worker,'generate',side_effect=generate),patch.object(image_worker,'review_image',new=AsyncMock(return_value=reject)):
            for _ in range(2):
                image_worker.launch(key);await image_worker.pending[key];await asyncio.sleep(0)
    asyncio.run(run())
    assert seen==[(1,0),(1,1),(1,2),(2,0),(2,1),(2,2)]
    assert recipe_images.status(key)['generation_cycle']==2
    assert len(recipe_images.status(key)['attempts'])==3


@pytest.mark.parametrize('previous_status',['withheld','failed'])
def test_legacy_no_photo_result_can_be_queued_again(monkeypatch,previous_status):
    from app import image_worker
    spec=recipe_images.ImageSpec(title='Tomato omelet',ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=['Cook an omelet.'])
    key=recipe_images.prepare(spec)
    recipe_images.write_json(recipe_images.CACHE/(key+'.status.json'),{'status':previous_status,'detail':'Old image unavailable.'})
    monkeypatch.setattr(image_worker,'CACHE',recipe_images.CACHE)
    monkeypatch.setattr(image_worker,'ready',True)
    monkeypatch.setattr(image_worker,'pending',{})
    with patch.object(image_worker,'launch') as launch:
        asyncio.run(image_worker.create(key))
    launch.assert_called_once_with(key)


@pytest.mark.parametrize('title,steps',[
    ('Tomato egg soup','Simmer tomatoes and drizzle beaten eggs into the broth.'),
    ('Tomato egg stir-fry','Scramble beaten eggs and stir-fry with tomatoes.'),
    ('Steamed eggs','Beat eggs with water and steam until set.')])
def test_image_review_receives_actual_recipe_and_cooking_sequence(tmp_path,title,steps):
    import httpx
    from app.image_review import review_image
    path=tmp_path/'candidate.webp';path.write_bytes(b'image')
    spec=recipe_images.ImageSpec(title=title,ingredients=[{'name':'eggs','amount':'2'},{'name':'tomatoes','amount':'200 g'}],steps=[steps])
    reply=ImageReview(matches_dish=True,main_ingredients_match=True,cooking_method_match=True,appearance_match=True,confidence=.96,reason='Matches this dish.')
    response=httpx.Response(200,json={'choices':[{'message':{'content':reply.model_dump_json()}}]},request=httpx.Request('POST','http://127.0.0.1/v1/chat/completions'))
    model=AsyncMock(return_value=response)
    with patch('app.image_review.httpx.AsyncClient.post',new=model):asyncio.run(review_image(spec,path))
    prompt=model.call_args.kwargs['json']['messages'][0]['content'][0]['text']
    assert title in prompt and steps in prompt and '200 g' in prompt
    assert 'actual ingredients and cooking sequence' in prompt


def test_bake_and_soup_follow_the_actual_egg_preparation():
    def spec(title,method,steps):return recipe_images.ImageSpec(title=title,method=method,ingredients=[{'name':'eggs'},{'name':'tomatoes'}],steps=[steps])
    prompt,_=recipe_images.prompt_for(spec('Tomato egg soup','soup','Drizzle beaten eggs into tomato broth.'))
    assert 'liquid soup' in prompt and 'feathery' in prompt
    prompt,_=recipe_images.prompt_for(spec('Tomato egg bake','bake','Whisk the eggs with tomato and bake until set.'))
    assert 'set surface' in prompt and 'no individual whole eggs' in prompt


def test_custom_soup_and_stir_fry_both_use_the_uniform_recipe_pipeline():
    def spec(title, foods=('tomatoes','eggs','onion')):
        return {'title':title,'cuisine':'Chinese','ingredients':[{'name':n} for n in foods],'steps':['Cook the ingredients.']}
    soup=client.post('/api/recipe-images/prepare',json=spec('Quick Chinese Tomato Egg Soup')).json()
    stir=client.post('/api/recipe-images/prepare',json=spec('Quick Chinese Tomato Egg Stir-Fry')).json()
    assert soup['status']==stir['status']=='not_started'
    assert soup['key']!=stir['key']
    for image in [soup,stir]:
        assert 'url' not in image
        saved=recipe_images.ImageSpec.model_validate_json((recipe_images.CACHE/(image['key']+'.spec.json')).read_text())
        assert saved.ingredients[0].name=='tomatoes'


@pytest.mark.parametrize('title,cuisine,foods',[
    ('Tomato tofu soup','Chinese',['tomatoes','tofu']),
    ('Tomato egg fried rice','Chinese',['tomatoes','eggs','rice']),
    ('Steamed tomato eggs','Chinese',['tomatoes','eggs']),
    ('Tomato frittata','Italian',['tomatoes','eggs']),
    ('Tomato egg stir-fry','Chinese',['tomatoes','eggs','chicken'])])
def test_every_custom_dish_requires_its_own_generated_image(title,cuisine,foods):
    spec=recipe_images.ImageSpec(title=title,cuisine=cuisine,ingredients=[{'name':x} for x in foods],steps=['Cook the ingredients.'])
    key=recipe_images.prepare(spec)
    assert recipe_images.status(key)=={'status':'not_started'}
