"""Real multi-cuisine, named-dish adaptation and recipe-image checks."""
import asyncio
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import uuid

import httpx

CASES=[{'id':c.lower(),'mode':'pantry','ingredients':['tomatoes','eggs','onions'],'preferences':{'cuisine':c,'servings':2,'max_minutes':30,'max_extra_ingredients':3,'equipment':['stovetop']}} for c in ['Italian','Japanese','Indian','American','Mexican','Nigerian']]
CASES += [{'id':'mapo-'+c.lower(),'mode':'dish','dish_name':'Mapo tofu','ingredients':[],'preferences':{'cuisine':c,'servings':5,'max_minutes':60,'max_extra_ingredients':3,'equipment':['stovetop','oven','steamer','microwave','blender','grill']}} for c in ['Indian','Italian','Japanese']]

async def main(only=None):
    output=Path('evaluations/cuisine-results.json')
    records=json.loads(output.read_text())["records"] if only and output.exists() else []
    async with httpx.AsyncClient(base_url='http://127.0.0.1:7860',timeout=20,headers={'X-Kitchen-ID':str(uuid.uuid4())}) as client:
        for attempt in range(20):
            try:
                (await client.get('/api/health')).raise_for_status(); break
            except httpx.HTTPError:
                if attempt == 19: raise
                await asyncio.sleep(1)
        async def run(case):
            start=time.monotonic()
            payload={k:v for k,v in case.items() if k!='id'}
            created=await client.post('/api/tasks',json=payload,headers={'Idempotency-Key':str(uuid.uuid4())});created.raise_for_status()
            job=created.json()
            while job['status'] in ['queued','running']:
                if time.monotonic()-start>1000: raise RuntimeError('Task wait exceeded')
                await asyncio.sleep(2)
                response=await client.get('/api/tasks/'+job['id']);response.raise_for_status();job=response.json()
            record={'case':case['id'],'input':payload,'elapsed_seconds':round(time.monotonic()-start,2),'job':job}
            if job['status']=='succeeded':
                assert job['result']['recipes']
                assert all(r['cuisine']==payload['preferences']['cuisine'] for r in job['result']['recipes'])
                if case['id'].startswith('mapo-'):
                    assert job['result']['trace']['adapted'] and job['result']['warnings']
                first=job['result']['recipes'][0]
                key=first['illustration_key']
                img=await client.post('/api/recipe-images/'+key+'/generate')
                img.raise_for_status()
                for _ in range(180):
                    image=(await client.get('/api/recipe-images/'+key+'/status')).json()
                    if image['status'] in ['ready','failed']: break
                    await asyncio.sleep(1)
                assert image['status']=='ready',image
                response=await client.get(image['url']); assert response.status_code==200 and response.headers['content-type']=='image/webp'
                record['image']={'key':key,'status':image['status'],'bytes':len(response.content)}
            records[:] = [r for r in records if r["case"] != record["case"]]
            records.append(record)
            output.write_text(json.dumps({'checked_utc':datetime.now(timezone.utc).isoformat(),'records':records},indent=2))
            print(json.dumps({'case':case['id'],'status':job['status'],'elapsed_seconds':record['elapsed_seconds'],'recipes':[r['title'] for r in job.get('result',{}).get('recipes',[])] if job.get('result') else [],'error':job.get('error'),'image':record.get('image')}),flush=True)
        await asyncio.gather(*(run(case) for case in CASES if not only or case["id"] in only))
    if any(x['job']['status']!='succeeded' for x in records): raise RuntimeError('Some live cases failed; inspect results')

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--case',action='append');args=parser.parse_args()
    asyncio.run(main(args.case))
