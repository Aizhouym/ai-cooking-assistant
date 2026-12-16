"""One local FLUX image worker with a recipe-bound prompt and appearance review."""
from __future__ import annotations
import asyncio
import json
import hashlib
import logging
import os
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from app.recipe_images import CACHE, IMAGE_MODEL, REVIEW_VERSION, DISPLAY_POLICY, ImageSpec, prompt_for, status, validate_key, write_json
from app.image_review import review_image, describe_image

LOG = logging.getLogger('uvicorn.error')
MODEL_DIR = os.getenv('COOK_IMAGE_MODEL_DIR', str(Path.home() / '.cache/cook-tonight/flux2-klein-4b'))
GPU = int(os.getenv('COOK_IMAGE_GPU', '0'))
pipeline = None
pending = {}
lock = None
ready = False
load_error = None


def load_pipeline():
    import torch
    from diffusers import Flux2KleinPipeline
    global pipeline
    torch.set_num_threads(2)
    pipeline = Flux2KleinPipeline.from_pretrained(MODEL_DIR, torch_dtype=torch.bfloat16,
                                                 use_safetensors=True, local_files_only=True).to(f'cuda:{GPU}')
    pipeline.vae.enable_tiling()
    pipeline.set_progress_bar_config(disable=True)
    LOG.info('image_model_ready model=%s gpu=%s', IMAGE_MODEL, GPU)


async def initialize():
    global ready, load_error
    try:
        await asyncio.to_thread(load_pipeline)
        ready = True
        for path in CACHE.glob('*.status.json'):
            try:
                saved = json.loads(path.read_text())
                if saved.get('status') in {'queued', 'running', 'checking', 'describing'} or saved.get('updating'):
                    launch(path.name.split('.')[0])
            except (ValueError, OSError):
                LOG.warning('image_job_unreadable path=%s',path.name)
    except Exception as exc:
        load_error = type(exc).__name__
        LOG.exception('Image model failed to load')


@asynccontextmanager
async def lifespan(app):
    global lock
    lock = asyncio.Lock()
    task = asyncio.create_task(initialize())
    yield
    task.cancel()
    for job in pending.values():
        job.cancel()
    await asyncio.gather(task, *list(pending.values()), return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)


@app.get('/health')
async def health():
    return {'ready': ready, 'model': IMAGE_MODEL, 'load_error': load_error, 'queued': len(pending)}


def generate(key, attempt=0, cycle=0, caption=''):
    import torch
    spec = ImageSpec.model_validate_json((CACHE / f'{key}.spec.json').read_text())
    prompt, _ = prompt_for(spec, caption)
    with torch.inference_mode():
        image = pipeline(prompt=prompt, height=768, width=1024,
                         num_inference_steps=4, guidance_scale=1.0,
                         generator=torch.Generator(device=f'cuda:{GPU}').manual_seed(int(key[:8], 16) + cycle * 1009 + attempt)).images[0]
    temporary = CACHE / f'{key}.candidate.webp'
    image.save(temporary, format='WEBP', quality=90)
    torch.cuda.empty_cache()
    return temporary


async def run(key):
    async with lock:
        previous = status(key)
        cycle = previous.get('generation_cycle', 1)
        attempts = []
        publication = previous.get('publication', {}) if previous['status'] == 'ready' else {}
        selected_review = previous.get('review', {}) if previous['status'] == 'ready' else {}
        if previous['status'] == 'ready' and not publication:
            publication = {'policy':DISPLAY_POLICY,'image_sha256':selected_review['image_sha256']}
        best_score = review_score(selected_review) if selected_review else -1

        def progress(value):
            phase = value.get('status','ready')
            active = phase in {'queued','running','checking','describing'}
            if publication:
                value = {**value,'status':'ready','updating':active,'generation_status':phase,
                         'publication':publication,'review':selected_review}
            write_json(CACHE / f'{key}.status.json', {**value, 'generation_cycle':cycle, 'attempts':attempts})

        def publish(candidate, attempt):
            nonlocal publication
            content = candidate.read_bytes()
            temporary = CACHE / f'{key}.publishing.tmp'
            temporary.write_bytes(content)
            temporary.replace(CACHE / f'{key}.webp')
            publication = {'policy':DISPLAY_POLICY,'image_sha256':hashlib.sha256(content).hexdigest(),
                           'model':IMAGE_MODEL,'generation_cycle':cycle,'attempt':attempt+1}

        progress({'status': 'running'})
        try:
            spec = ImageSpec.model_validate_json((CACHE / f'{key}.spec.json').read_text())
            caption = spec.image_prompt
            if not caption:
                progress({'status':'describing', 'detail':'Describing the finished dish from your recipe.'})
                try:
                    caption = await describe_image(spec)
                except Exception:
                    LOG.warning('image_caption_unavailable key=%s; using the exact recipe', key)
            correction = ''
            for attempt in range(3):
                progress({'status':'running','detail':'Generating the image from this recipe.'})
                write_json(CACHE / f'{key}.render.json', {'recipe_key':key,'model':IMAGE_MODEL,
                    'caption':caption,'prompt':prompt_for(spec,caption)[0], 'previous_review':correction,
                    'generation_cycle':cycle,'attempt':attempt+1})
                try:
                    candidate = await asyncio.to_thread(generate, key, attempt, cycle, caption)
                except Exception:
                    LOG.exception('recipe_image_render_failed key=%s attempt=%s',key,attempt+1)
                    attempts.append({'attempt':attempt+1,'error':'render_failed'})
                    if attempt < 2:
                        await asyncio.sleep(1)
                    continue
                first_image = not publication
                if first_image:
                    publish(candidate, attempt)
                # Publish first, then review. The photo stays visible throughout refinement.
                progress({'status':'checking','detail':'Your illustration is ready; refining its appearance.'})
                try:
                    review = await review_image(spec.model_copy(update={'image_prompt':caption}), candidate)
                except Exception:
                    LOG.warning('recipe_image_review_unavailable key=%s; keeping the generated image',key)
                    attempts.append({'attempt':attempt+1,'review_error':'unavailable'})
                    break
                assessed = {**review.model_dump(),'accepted':review.accepted,'version':REVIEW_VERSION,
                            'image_sha256':hashlib.sha256(candidate.read_bytes()).hexdigest()}
                attempts.append({'attempt':attempt+1,**assessed})
                score = review_score(assessed)
                if first_image or score > best_score:
                    if not first_image:
                        publish(candidate, attempt)
                    selected_review = assessed
                    best_score = score
                if review.accepted:
                    break
                candidate.unlink(missing_ok=True)
                correction = review.reason
                if attempt < 2:
                    progress({'status':'describing','detail':'Refining the finished appearance from the same recipe.'})
                    try:
                        caption = await describe_image(spec, correction)
                    except Exception:
                        LOG.warning('image_caption_repair_unavailable key=%s', key)
            if publication:
                progress({'status':'ready','detail':'AI-generated serving illustration. Appearance may vary.'})
            else:
                progress({'status':'failed','retry_after':15,'detail':'The image service is recovering. Generation will retry automatically.'})
        except asyncio.CancelledError:
            progress({'status': 'queued'})
            raise
        except Exception:
            LOG.exception('recipe_image_failed key=%s', key)
            progress({'status':'ready' if publication else 'failed','retry_after':15,
                      'detail':'AI-generated serving illustration. Appearance may vary.' if publication
                      else 'The image service is recovering. Generation will retry automatically.'})
        finally:
            (CACHE / f'{key}.candidate.webp').unlink(missing_ok=True)
            (CACHE / f'{key}.publishing.tmp').unlink(missing_ok=True)


def review_score(review):
    """Use review to choose improvements, never to suppress an illustration."""
    checks = ('matches_dish','main_ingredients_match','cooking_method_match','appearance_match')
    return sum(bool(review.get(name)) for name in checks) + 4 * bool(review.get('accepted')) + float(review.get('confidence',0)) / 10


def launch(key):
    if key not in pending:
        existing = status(key)
        cycle = existing.get('generation_cycle', 0) + 1
        queued = ({**existing,'updating':True,'generation_status':'queued'}
                  if existing['status'] == 'ready' else {'status':'queued'})
        write_json(CACHE / f'{key}.status.json', {**queued,'generation_cycle':cycle})
        task = asyncio.create_task(run(key))
        pending[key] = task
        task.add_done_callback(lambda _: pending.pop(key, None))


@app.post('/generate/{key}')
async def create(key: str):
    try:
        validate_key(key)
    except ValueError:
        raise HTTPException(404, 'Image not found') from None
    if not (CACHE / f'{key}.spec.json').exists():
        raise HTTPException(404, 'Recipe image specification not found')
    if status(key)['status'] == 'ready':
        return status(key)
    if not ready:
        raise HTTPException(503, 'The photo model is warming up. Please retry shortly.')
    if len(pending) >= 24 and key not in pending:
        raise HTTPException(429, 'Photos are queued. Please retry shortly.')
    launch(key)
    return status(key)
