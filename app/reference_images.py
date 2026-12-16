"""Small curated image set with conservative dish matching and explicit AI labels."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from app.ingredients import ingredient_key, PANTRY_STAPLES

ROOT = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=1)
def references():
    entries = json.loads((ROOT / 'data/reference-images.json').read_text())
    result = []
    for entry in entries:
        path = ROOT / 'web/assets' / entry['asset']
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == entry['sha256']:
            result.append(entry)
    return result


def reference_for(spec):
    if spec.cuisine.strip().casefold() != 'chinese':
        return None
    title = spec.title.casefold()
    if re.search(r'\b(?:steam|steamed|custard|omelet|omelette|frittata|rolled|tamagoyaki|poached|boiled|noodles?|rice)\b', title):
        return None
    if re.search(r'\b(?:soup|broth)\b', title):
        method = 'soup'
    elif re.search(r'\b(?:stir[- ]?fry|scrambl(?:e|ed)|skillet)\b', title):
        method = 'pan'
    else:
        return None
    foods = {ingredient_key(x.name) for x in spec.ingredients} - PANTRY_STAPLES
    for entry in references():
        required = set(entry['main_ingredients'])
        if entry['method'] == method and required <= foods <= required | set(entry['allowed_extras']):
            return {'status':'ready', 'kind':'reference', 'url':'/static/assets/' + entry['asset'],
                    'label':'AI reference image', 'reference_id':entry['id'],
                    'detail':'AI reference image for this dish style. Appearance and portions may differ; follow your recipe.'}
    return None
