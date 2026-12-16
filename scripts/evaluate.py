"""Small, inspectable live checks. Optional paired raw-prompt comparison uses the same model/settings."""
from __future__ import annotations
import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.main import (MODEL_NAME, RecipeBatch, RecommendRequest, PANTRY_STAPLES, model_json,
                      build_recipe_instruction, ingredient_key, recipe_is_allowed,
                      near_duplicate, equipment_allowed, unlisted_step_ingredients)
from app.recipe_quality import consistency_issues


def score(data, request):
    try:
        batch = RecipeBatch.model_validate(data)
    except Exception as exc:
        return {'valid_schema': False, 'error': str(exc), 'recipes': 0}
    keys = {ingredient_key(x) for x in request.ingredients}
    details = []
    for recipe in batch.recipes:
        extra = [x.name for x in recipe.ingredients if ingredient_key(x.name) not in keys | PANTRY_STAPLES]
        details.append({
            'title': recipe.title,
            'diet_and_avoidance': recipe_is_allowed(recipe, request.preferences),
            'time_and_servings': recipe.minutes <= request.preferences.max_minutes and recipe.servings == request.preferences.servings,
            'shopping_limit': len(extra) <= request.preferences.max_extra_ingredients,
            'equipment': equipment_allowed(recipe, request.preferences),
            'listed_step_ingredients': not unlisted_step_ingredients(recipe),
            'recipe_consistency': not consistency_issues(recipe, request.preferences),
            'consistency_issues': consistency_issues(recipe, request.preferences),
            'declared_cuisine': not request.preferences.cuisine or ingredient_key(recipe.cuisine) == ingredient_key(request.preferences.cuisine),
            'calorie_coverage': {ingredient_key(x.name) for x in recipe.ingredients} <= {ingredient_key(x.name) for x in recipe.calorie_components} if recipe.source_name != 'UniTools' else recipe.calories_total is not None,
            'extra_ingredients': extra,
        })
    duplicate_pairs = [[a.title,b.title] for i,a in enumerate(batch.recipes) for b in batch.recipes[i+1:] if near_duplicate(a,b)]
    return {'valid_schema': True, 'recipes': len(batch.recipes), 'checks': details, 'near_duplicates': duplicate_pairs}


async def run(args):
    cases = json.loads(Path('evaluations/cases.json').read_text())
    records=[]
    for case in cases:
        if args.case and case['id'] != args.case: continue
        request = RecommendRequest.model_validate({k:v for k,v in case.items() if k != 'id'})
        prefs = request.preferences
        input_data = {'mode': request.mode, 'dish_name': request.dish_name, 'available_ingredients':request.ingredients,
                      **prefs.model_dump(exclude={'equipment'}), 'available_equipment':prefs.equipment}
        # Match requested recipe count, JSON format, model, sampling settings, token budget, and scoring.
        improved = build_recipe_instruction(input_data, 2)
        baseline = ('Create up to 2 home cooking recipes for these preferences. Write all values in English. '
                    'Include ingredients with quantities, timing, steps, and calorie_components (whole-quantity kcal for every ingredient). '
                    'Return JSON: {"recipes":[{"title":"name","description":"description","cuisine":"country",'
                    '"minutes":20,"servings":2,"ingredients":[{"name":"food","amount":"quantity"}],'
                    '"steps":["step one","step two"],"tips":"","calorie_components":[{"name":"food","kcal":100}]}]}. '
                    'Preferences: '+json.dumps(input_data))
        for variant, prompt in ([('baseline',baseline),('improved',improved)] if args.compare else [('improved',improved)]):
            started=time.monotonic()
            record={'case':case['id'],'variant':variant,'input':request.model_dump(),'prompt':prompt,
                    'system':'You are a practical home cooking assistant. Return only JSON in English.', 'model':MODEL_NAME,
                    'temperature':.7,'top_p':.8,'max_tokens':3200}
            try:
                result=await model_json(record['system'],[{'type':'text','text':prompt}],3200)
                record.update(output=result, score=score(result,request))
            except Exception as exc:
                record['error']=str(getattr(exc,'detail',exc))
            record['elapsed_seconds']=round(time.monotonic()-started,2)
            records.append(record)
            print(json.dumps({k:v for k,v in record.items() if k in {'case','variant','score','error','elapsed_seconds'}}),flush=True)
            Path(args.output).parent.mkdir(parents=True,exist_ok=True)
            Path(args.output).write_text(json.dumps({'created_utc':datetime.now(timezone.utc).isoformat(),
                'scope':'Paired raw text-prompt smoke checks only; no retries, library retrieval, or post-filtering. Not an independent vision, nutrition, or cooking accuracy evaluation.',
                'sampling_note':'Same sampling settings; no fixed seed, so individual generations can vary.',
                'records':records},indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compare',action='store_true')
    parser.add_argument('--case')
    parser.add_argument('--output',default='evaluations/prompt-results.json')
    asyncio.run(run(parser.parse_args()))
