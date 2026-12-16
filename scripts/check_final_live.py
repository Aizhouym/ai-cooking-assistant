"""Actual final-review smoke checks; keep separate from controlled regression tests."""
import asyncio
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.main import Recipe, Preferences
from app.recipe_quality import consistency_issues
from app.recipe_images import CACHE, ImageSpec
from app.image_review import review_image


async def main():
    report = {'checked_utc': datetime.now(timezone.utc).isoformat(), 'scope': 'Actual model and image-service smoke checks, not independent cooking/vision accuracy measurements.', 'cases': []}
    output = Path('evaluations/final-quality.json')
    def save(): output.write_text(json.dumps(report, indent=2))
    async with httpx.AsyncClient(base_url='http://127.0.0.1:7860', timeout=20, headers={'X-Kitchen-ID':str(uuid.uuid4())}) as client:
        for _ in range(120):
            try:
                if (await client.get('/api/health')).json()['model_connected']: break
            except httpx.HTTPError: pass
            await asyncio.sleep(5)
        else: raise RuntimeError('Model did not start')
        old = CACHE / 'df8a8eb0c0fe931dd0ffabfb86b3a1ed.webp'
        if old.exists():
            start = time.monotonic()
            spec = ImageSpec(title='Tomato egg stir-fry', cuisine='Chinese', ingredients=[{'name':'tomatoes'},{'name':'eggs'}], steps=['Scramble the eggs.','Stir-fry the tomatoes and fold in the cooked eggs.'])
            review = await review_image(spec, old)
            report['known_wrong_image'] = {'review':review.model_dump(), 'accepted':review.accepted, 'seconds':round(time.monotonic()-start,2)}
            save(); assert not review.accepted, 'Known wrong yellow-ball illustration passed review'
            print('KNOWN_WRONG_IMAGE_REJECTED', flush=True)
        white_chunks = CACHE / '74902d594bfb66f599284083cc80d66f.webp'
        if white_chunks.exists():
            spec = ImageSpec(title='Tomato egg stir-fry', cuisine='Chinese', ingredients=[{'name':'tomatoes'},{'name':'eggs'}], steps=['Beat whole eggs and scramble them.','Stir-fry tomatoes and return the cooked eggs.'])
            review = await review_image(spec, white_chunks)
            report['white_chunk_image_review'] = {**review.model_dump(), 'accepted': review.accepted}
            save(); assert not review.accepted, 'White cauliflower-like chunks must not pass as scrambled whole eggs'
            print('WHITE_CHUNK_IMAGE_REJECTED', flush=True)
        for case in [
            {'name':'mild-tomato-egg','dish_name':'Tomato egg stir-fry','ingredients':['tomatoes','eggs'], 'cuisine':'Chinese'},
            {'name':'bibimbap','dish_name':'Bibimbap','ingredients':['rice','eggs','carrots','spinach'], 'cuisine':'Korean'}
        ]:
            start=time.monotonic()
            payload={'mode':'dish','dish_name':case['dish_name'],'ingredients':case['ingredients'],
                     'preferences':{'cuisine':case['cuisine'],'taste':'mild','servings':2,'max_minutes':45,'max_extra_ingredients':3,'equipment':['stovetop']}}
            r=await client.post('/api/tasks',json=payload,headers={'Idempotency-Key':str(uuid.uuid4())});r.raise_for_status();job=r.json()
            while job['status'] in ['queued','running']:
                assert time.monotonic()-start<500,'Recipe timeout'
                await asyncio.sleep(2);r=await client.get('/api/tasks/'+job['id']);r.raise_for_status();job=r.json()
            report['cases'].append({'name':case['name'],'seconds':round(time.monotonic()-start,2),'job':job});save()
            assert job['status']=='succeeded',job.get('error')
            recipes=job['result']['recipes'];assert recipes
            assert any(x['source_name']=='Cook Tonight AI' for x in recipes),'No actual AI recipe'
            for recipe in recipes:
                assert not consistency_issues(Recipe.model_validate(recipe),Preferences.model_validate(payload['preferences']))
            print('RECIPE_OK',case['name'],report['cases'][-1]['seconds'],flush=True)
            if case['name']=='mild-tomato-egg':
                recipe=next(x for x in recipes if x['source_name']=='Cook Tonight AI');key=recipe['illustration_key'];start=time.monotonic()
                r=await client.post('/api/recipe-images/'+key+'/generate');r.raise_for_status()
                while True:
                    image=(await client.get('/api/recipe-images/'+key+'/status')).json()
                    if image['status'] in ['ready','failed']: break
                    assert time.monotonic()-start<300,'Image timeout'
                    await asyncio.sleep(2)
                report['generated_image']={'seconds':round(time.monotonic()-start,2),'status':image};save()
                assert image['status']=='ready',image
                if image['status']=='ready':
                    r=await client.get(image['url']);r.raise_for_status();assert len(r.content)>10000 and (image.get('publication') or image.get('review',{}).get('image_sha256'))
                else:
                    assert (await client.get('/api/recipe-images/'+key)).status_code==404
                print('IMAGE_CHECKED',image['status'],report['generated_image']['seconds'],flush=True)
        report['passed']=True;save()


if __name__=='__main__': asyncio.run(main())
