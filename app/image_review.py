"""Review rendered illustrations and guide optional refinements in the background."""
import base64
import json
import os
import re

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.recipe_images import prompt_for, caption_has_process
from app.ingredients import ingredient_key


class ImageReview(BaseModel):
    model_config = ConfigDict(strict=True)
    matches_dish: bool
    main_ingredients_match: bool
    cooking_method_match: bool
    appearance_match: bool
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=800)

    @property
    def accepted(self):
        return (self.matches_dish and self.main_ingredients_match and self.cooking_method_match
                and self.appearance_match and self.confidence >= .85)


async def describe_image(spec, correction=''):
    """Qwen describes the same frozen recipe; it never supplies another recipe."""
    request = (
        'Describe the final cooked appearance of THIS recipe for a food photograph. '
        'Do not change the recipe, invent ingredients, add sides, herbs, garnish, cheese, or other foods. '
        'Use at most 80 words. Describe static food shapes and textures, colours and the serving dish. '
        'Describe the FINISHED RESULT ONLY. Do not explain how it was made or include clauses about cooking, '
        'drizzling, pouring, stirring, lifting or whisking. Beaten whole eggs cooked in liquid have small, irregular, '
        'feathery pale yellow flakes, not uniform long cords. The completed dish is at rest, '
        'without hands or utensils in action. Do not describe raw ingredient arrangements. '
        'Return only JSON: {"image_prompt":"...","visible_ingredients":["exact ingredient names from the recipe"]}. '
        'Avoid comparisons to other foods. '
        + ('A previous image was rejected: '+correction[:800]+'. Correct it by positively describing the intended finished food. '
           'Do not repeat the names of incorrect foods or objects from that feedback in image_prompt. ' if correction else '')
        + 'Recipe: '+spec.model_dump_json()
    )
    url = os.getenv('QWEN_API_BASE', 'http://127.0.0.1:8001/v1').rstrip('/')
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(url+'/chat/completions',json={
            'model':os.getenv('QWEN_MODEL','Qwen/Qwen3.8-27B-FP8'),'max_tokens':300,'temperature':.2,
            'chat_template_kwargs':{'enable_thinking':False},
            'messages':[{'role':'user','content':request}]})
    response.raise_for_status()
    raw=response.json()['choices'][0]['message']['content'].strip().removeprefix('```json').removeprefix('```').removesuffix('```').strip()
    data=json.loads(raw)
    allowed={ingredient_key(x.name) for x in spec.ingredients}
    if not isinstance(data.get('image_prompt'),str) or not {ingredient_key(x) for x in data['visible_ingredients']} <= allowed:
        raise ValueError('The visual description introduced another food')
    if caption_has_process(data['image_prompt']):
        raise ValueError('Describe the completed food rather than a cooking action')
    return data['image_prompt'][:1200]


async def review_image(spec, path):
    visual, _ = prompt_for(spec)
    prompt = (
        'Check whether this candidate illustration accurately represents the finished recipe. '
        'Judge the IMAGE rather than assuming it matches the text. Reject a different dish, raw food, '
        'wrong cooking method, obvious missing main ingredients or unexpected main ingredients. '
        'This must be a COMPLETED serving at rest. Reject any visible stream of egg or other food being poured, '
        'drizzled, lifted, stirred or cooked. Even if the ingredients match, a cooking-in-progress image fails appearance_match. '
        'Read the actual ingredients and cooking sequence: whisked eggs are a mixed cooked egg preparation, '
        'egg-drop soup has broth and delicate ribbons, and a bake has a set baked surface. '
        'Prepared egg whites may be pale; evaluate the actual cooking method rather than demanding one universal egg shape. '
        'Ignore minor plating and portion differences. Reject obvious added main ingredients, raw eggs when the recipe cooks them, '
        'or an obviously different preparation. When uncertain, reject. '
        'Return JSON only: {"matches_dish":bool,"main_ingredients_match":bool,'
        '"cooking_method_match":bool,"appearance_match":bool,"confidence":0.0,"reason":"brief visible evidence"}. '
        f'Recipe: {spec.model_dump_json()}. Expected appearance: {visual}'
    )
    url = os.getenv('QWEN_API_BASE', 'http://127.0.0.1:8001/v1').rstrip('/')
    payload = {'model': os.getenv('QWEN_MODEL', 'Qwen/Qwen3.8-27B-FP8'), 'temperature': 0,
               'max_tokens': 350, 'chat_template_kwargs': {'enable_thinking': False},
               'messages': [{'role': 'user', 'content': [
                   {'type': 'text', 'text': prompt},
                   {'type': 'image_url', 'image_url': {'url': 'data:image/webp;base64,' + base64.b64encode(path.read_bytes()).decode()}}
               ]}]}
    async with httpx.AsyncClient(timeout=90) as client:
        response = await client.post(url + '/chat/completions', json=payload)
    response.raise_for_status()
    answer = response.json()['choices'][0]['message']['content'].strip()
    answer = answer.removeprefix('```json').removeprefix('```').removesuffix('```').strip()
    return ImageReview.model_validate(json.loads(answer))
