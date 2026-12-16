"""Run the fixed text cases through the actual asynchronous HTTP API."""
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.evaluate import score
from app.main import RecommendRequest

base = 'http://127.0.0.1:7860'
records=[]
with httpx.Client(base_url=base, timeout=20, headers={'X-Kitchen-ID':str(uuid.uuid4())}) as client:
    for case in json.loads(Path('evaluations/cases.json').read_text()):
        payload={k:v for k,v in case.items() if k!='id'}
        started=time.monotonic()
        created=client.post('/api/tasks',json=payload,headers={'Idempotency-Key':str(uuid.uuid4())})
        created.raise_for_status()
        job=created.json()
        states=[]
        while True:
            if not states or states[-1]!=job['status']: states.append(job['status'])
            if job['status'] in {'succeeded','failed','cancelled'}: break
            if time.monotonic()-started>400: raise RuntimeError('Timed out waiting for '+job['id'])
            time.sleep(1.5)
            response=client.get('/api/tasks/'+job['id']); response.raise_for_status(); job=response.json()
        record={'case':case['id'],'input':payload,'job':job,'states':states,'elapsed_seconds':round(time.monotonic()-started,2)}
        if job['result']: record['score']=score(job['result'],RecommendRequest.model_validate(payload))
        records.append(record)
        Path('evaluations/live-results.json').write_text(json.dumps({'created_utc':datetime.now(timezone.utc).isoformat(),'records':records},indent=2))
        print(json.dumps({k:v for k,v in record.items() if k in {'case','states','elapsed_seconds','score'}}),flush=True)
        if job['status']!='succeeded': raise RuntimeError(job['error'])
        if not record['score']['recipes']: raise RuntimeError('No recipes')
        for checks in record['score']['checks']:
            if not all(value for value in checks.values() if isinstance(value,bool)): raise RuntimeError('Failed checks: '+str(checks))
        if record['score']['near_duplicates']: raise RuntimeError('Duplicate recipes')
