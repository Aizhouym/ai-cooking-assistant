"""The exact American/oven-only/milk-allergy request must remain usable."""
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app.main import (app, Recipe, RecommendRequest, equipment_for, equipment_allowed,
                      unlisted_food_in_text, recipe_is_allowed, kitchen_fallbacks,
                      build_recipe_instruction)
from app.recipe_quality import consistency_issues

client=TestClient(app)
PAYLOAD={'mode':'pantry','ingredients':['tomatoes','onion','eggs'],
         'preferences':{'servings':4,'max_minutes':45,'diet':'any','allergies':['milk'],
                        'excluded':[],'cuisine':'American','taste':'spicy','max_extra_ingredients':3,'equipment':['oven']}}


def bake(steps):
    return Recipe(title='Tomato and onion egg bake',description='A breakfast bake',cuisine='American',minutes=35,servings=4,
        ingredients=[{'name':'tomatoes','amount':'4'},{'name':'onion','amount':'1'},{'name':'eggs','amount':'8'}],steps=steps)


def test_baking_pan_does_not_require_a_stovetop():
    r=bake(['Preheat the oven to 375 F. Grease a baking pan.',
            'Dice the tomatoes and onion and put them in the pan.',
            'Whisk the eggs and pour them into the baking pan. Bake for 25 minutes.'])
    assert equipment_for(r)==['oven']
    assert equipment_allowed(r,RecommendRequest.model_validate(PAYLOAD).preferences)


def test_frying_before_baking_still_requires_a_stovetop():
    r=bake(['Heat oil in an oven-safe skillet over medium heat and saute the onion.',
            'Add the tomatoes and eggs and bake in the oven.'])
    assert 'stovetop' in equipment_for(r)
    assert not equipment_allowed(r,RecommendRequest.model_validate(PAYLOAD).preferences)


def test_prepared_vegetables_refer_back_to_listed_food():
    names='tomatoes onion eggs salt cayenne pepper'
    assert not unlisted_food_in_text('Dice the tomatoes and onion. Roast the vegetables until softened. Add the seasonings.',names)
    assert unlisted_food_in_text('Add the tomatoes and some vegetables.',names)
    assert unlisted_food_in_text('Add the tomatoes and vegetables.',names)
    assert unlisted_food_in_text('Add carrots to the vegetables.',names)
    assert unlisted_food_in_text('Add the herbs.',names)


def test_oven_only_prompt_does_not_request_a_stovetop_prestep():
    prompt=build_recipe_instruction({'cuisine':'American','available_equipment':['oven']},1)
    assert 'OVEN ONLY' in prompt and 'Roast vegetables directly in a baking dish first' in prompt


@pytest.mark.parametrize('failure',['empty','offline'])
def test_matching_kitchen_recipe_recovers_without_relaxing_preferences(failure):
    model=AsyncMock(return_value={'recipes':[]}) if failure=='empty' else AsyncMock(side_effect=HTTPException(503,'Model offline'))
    with patch('app.main.catalog_matches',return_value=[]),patch('app.main.model_json',new=model):
        response=client.post('/api/recommend',json=PAYLOAD)
    assert response.status_code==200,response.text
    result=response.json();r=Recipe.model_validate(result['recipes'][0]);prefs=RecommendRequest.model_validate(PAYLOAD).preferences
    assert result['trace']['kitchen_recipe_used']
    assert r.cuisine=='American' and r.servings==4 and r.minutes<=45
    assert r.source_name=='Cook Tonight Kitchen'
    assert r.equipment==['oven'] and r.to_prepare==[]
    assert r.available==['eggs','tomatoes','onion']
    assert recipe_is_allowed(r,prefs) and not consistency_issues(r,prefs)
    assert r.calories_total>0 and r.calories_per_serving>0
    assert 'cayenne pepper' in [x.name for x in r.ingredients]


@pytest.mark.parametrize('change',[{'allergies':['eggs']},{'diet':'vegan'},{'max_minutes':20},{'equipment':[]},{'cuisine':'Italian'},{'excluded':['onion']}])
def test_kitchen_recipe_never_overrides_a_conflicting_preference(change):
    payload={**PAYLOAD,'preferences':{**PAYLOAD['preferences'],**change}}
    request=RecommendRequest.model_validate(payload)
    assert kitchen_fallbacks(request,{'tomato','onion','egg'})==[]


def test_mild_kitchen_recipe_does_not_add_pepper_heat():
    payload={**PAYLOAD,'preferences':{**PAYLOAD['preferences'],'taste':'mild','max_extra_ingredients':0}}
    request=RecommendRequest.model_validate(payload)
    recipes=kitchen_fallbacks(request,{'tomato','onion','egg'})
    assert len(recipes)==1
    assert all('pepper' not in x.name for x in recipes[0].ingredients)
