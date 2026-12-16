"""Recipe-specific image specifications and cache shared by app and image worker."""
from __future__ import annotations
import hashlib
import json
import os
import re
from pathlib import Path
from pydantic import BaseModel, Field

CACHE = Path(os.getenv('COOK_IMAGE_CACHE', Path(__file__).resolve().parent.parent / '.runtime/recipe-images'))
IMAGE_MODEL = 'black-forest-labs/FLUX.2-klein-4B@e7b7dc27f91deacad38e78976d1f2b499d76a294'
REVIEW_VERSION = 5
DISPLAY_POLICY = 'always-illustrate-v1'

class ImageIngredient(BaseModel):
    name: str = Field(max_length=100)
    amount: str = Field(default='', max_length=200)

class ImageSpec(BaseModel):
    title: str = Field(min_length=1, max_length=150)
    cuisine: str = Field(default='', max_length=80)
    ingredients: list[ImageIngredient] = Field(min_length=1, max_length=60)
    steps: list[str] = Field(min_length=1, max_length=30)
    servings: int = Field(default=2, ge=1, le=12)
    method: str = Field(default='', max_length=30)
    image_prompt: str = Field(default='', max_length=1200)


def validate_key(key: str):
    if not re.fullmatch(r'[a-f0-9]{32}', key):
        raise ValueError('Invalid image key')
    return key


def write_json(path: Path, value):
    CACHE.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.' + os.urandom(4).hex() + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False))
    temporary.replace(path)


def prepare(spec: ImageSpec) -> str:
    value = spec.model_dump()
    # Text, quantities, method, and image all refer to the same immutable recipe.
    serialized = json.dumps({'version': 8, 'review_version': REVIEW_VERSION, 'model': IMAGE_MODEL, **value}, sort_keys=True, ensure_ascii=False)
    key = hashlib.sha256(serialized.encode()).hexdigest()[:32]
    path = CACHE / f'{key}.spec.json'
    if not path.exists():
        write_json(path, value)
    return key


def status(key):
    validate_key(key)
    path = CACHE / f'{key}.status.json'
    saved = json.loads(path.read_text()) if path.exists() else {'status': 'not_started'}
    image = CACHE / f'{key}.webp'
    review = saved.get('review', {})
    publication = saved.get('publication', {})
    if image.exists():
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        published = (publication.get('policy') == DISPLAY_POLICY and publication.get('image_sha256') == digest)
        legacy = review.get('accepted') is True and review.get('image_sha256') == digest
        if published or legacy:
            return {**saved, 'status':'ready', 'updating':saved.get('updating',False),
                    'url':f'/api/recipe-images/{key}?v={digest[:16]}',
                    'label':'AI-generated serving illustration · appearance may vary'}
    # File integrity and recipe identity still apply; visual review no longer blocks display.
    if saved.get('status') == 'ready':
        return {'status': 'not_started'}
    return saved


def caption_has_process(caption: str) -> bool:
    """A rendering caption describes food at rest, not its preparation in progress."""
    return bool(re.search(r'\b(?:drizzling|pouring|stirring|lifting|whisking)\b|\b(?:formed|created|made|prepared) by\b', caption, re.I))


def prompt_for(spec: ImageSpec, caption: str = ''):
    ingredients = '; '.join(f'{x.name}: {x.amount}' if x.amount else x.name for x in spec.ingredients)
    steps = ' '.join(spec.steps)
    form = ''
    soup = spec.method == 'soup' or bool(re.search(r'\b(?:soup|broth)\b', spec.title, re.I))
    if spec.method == 'bake' or re.search(r'\b(?:bake|baked|casserole)\b', spec.title, re.I):
        form = 'The finished dish is oven-baked, with a set surface, served in its baking dish. '
    elif soup:
        form = 'Show a bowl of liquid soup with the cooked ingredients in the broth. '
    egg = any(re.search(r'\beggs?\b', x.name, re.I) for x in spec.ingredients)
    if egg and re.search(r'\b(?:whisk|beat|beaten|whisked|scramble)\b', steps, re.I):
        if soup and re.search(r'\b(?:drizzle|ribbons?|egg[- ]?drop)\b', steps, re.I):
            form += 'The beaten whole egg forms small, irregular, feathery pale yellow cooked flakes dispersed through the broth. '
        else:
            form += 'The eggs were beaten together: yolks and whites are fully mixed into golden cooked egg, with no individual whole eggs or separate yolk circles. '
    prompt = (
        f'A realistic close-up food photograph of the finished {spec.cuisine} dish: {spec.title}. '
        + form + (caption or spec.image_prompt) + ' '
        + 'Show the cooked final result, not the cooking process or raw ingredient display. '
        'The finished food rests in its serving dish; a still life without hands or utensils in action. '
        'Use only the listed foods, with seasonings incorporated; no extra garnish, side dish, text, or collage. '
        f'Exact ingredients for {spec.servings} servings: {ingredients}. '
        # Qwen translates the cooking sequence into the finished appearance above.
        # Sending imperatives such as "drizzle" to the renderer can depict cooking in progress.
        'Natural window light, simple table, appetizing home cooking, realistic cooked food textures.'
    )
    negative = 'raw eggs, extra ingredients, garnish, text, watermark, collage'
    return prompt, negative
