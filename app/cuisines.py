"""Country aliases and concrete culinary guidance, separate from the output JSON schema."""
import re
from app.catalog import catalog_countries

GUIDANCE = {
 'Chinese': 'Use Chinese techniques such as wok stir-frying, egg-drop soup, steaming, or braising. Do not label the same recipe as several cuisines.',
 'Italian': 'Consider frittata, pomodoro, a simple sugo, risotto, or pasta if the ingredients permit. Use Italian methods and a recognizable dish identity; avoid soy-sauce stir-fries.',
 'Japanese': 'Consider donburi, tamagoyaki, Japanese-style omelet, or simmered dishes where appropriate. Dashi or mirin must be disclosed if needed; do not call generic Chinese stir-fry Japanese.',
 'Indian': 'Consider bhurji, a simple curry, dal, or sabzi with the appropriate technique and available ingredients. Give concrete spice amounts; do not just prefix a dish with Indian.',
 'American': 'Consider a breakfast scramble, omelet, hash, skillet supper, chili, or grilled dishes when ingredients allow. An ordinary soy-sauce stir-fry or seaweed rice bowl is not a representative American dish.',
 'Mexican': 'Consider huevos a la mexicana, a salsa, picadillo, tacos or quesadillas when the ingredients permit. Tortillas and cheese are additional ingredients if not provided.',
 'Korean': 'Consider gyeran-jjim, bokkeumbap, jeon, or a Korean rice bowl with the appropriate ingredients. Kimchi and gochujang are additional ingredients if needed.',
 'Thai': 'Consider Thai-style omelet, basil stir-fry, or a Thai soup. Do not assume basil, fish sauce, or coconut milk are already available.',
 'Vietnamese': 'Consider Vietnamese tomato egg soup, omelet, or kho. Clearly list any fish sauce or fresh herbs that are needed.',
 'Turkish': 'Consider menemen, a vegetable saute, or a simple pilaf when appropriate. Clearly list any extra peppers, yogurt, or grains.',
 'Nigerian': 'Consider Nigerian egg sauce, a simple tomato stew, or jollof-style rice where appropriate. Give the real cooking method and disclose rice, peppers, and proteins if needed.',
 'Ethiopian': 'Consider a simple vegetable or lentil wat where appropriate. Disclose lentils and spice blends if needed; do not label a generic rice bowl Ethiopian.',
}


def canonical_cuisine(value):
    original = value.strip()
    text = re.sub(r'[-_]', ' ', original.casefold())
    text = re.sub(r'\b(?:inspired|style|cuisine|dishes|food|recipes|cooking)\b', '', text)
    text = re.sub(r'\s+', ' ', text).strip()
    aliases = {'usa': 'American', 'united states of america': 'American', 'uk': 'British',
               'britain': 'British', 'south korea': 'Korean', 'viet nam': 'Vietnamese'}
    if text in aliases:
        return aliases[text]
    for country in catalog_countries():
        names = [country['name']['en'], country['cuisine']['en'].removesuffix(' cuisine'), country['code']]
        if text in [name.casefold() for name in names]:
            return country['cuisine']['en'].removesuffix(' cuisine')
    return original


def guidance(value):
    return GUIDANCE.get(canonical_cuisine(value), f'Use recognizable dishes, ingredients, and methods from {value}. Explain any adaptation honestly.')


def origin_for_dish(name, records):
    if not name.strip():
        return ''
    normalized = re.sub(r'[^a-z0-9]+',' ',name.casefold()).strip()
    for record in records:
        if normalized == re.sub(r'[^a-z0-9]+',' ',record['name']['en'].casefold()).strip():
            country=next((c for c in catalog_countries() if c['code']==record['country']),None)
            return country['cuisine']['en'].removesuffix(' cuisine') if country else ''
    return ''
