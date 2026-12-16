"""Conservative, inspectable checks before a recipe reaches the cooking plan."""
import difflib
import re
from fractions import Fraction

from app.ingredients import ingredient_key


MILD_HEAT = re.compile(
    r'\b(?:black pepper|white pepper|ground pepper|peppercorns?|cayenne(?: pepper)?|'
    r'chill?i(?:es|s)?(?: powder| flakes| oil| sauce)?|red pepper flakes?|hot sauce|'
    r'jalape[nñ]os?|serranos?|habaneros?|gochujang|sriracha|wasabi|hot paprika)\b', re.I)


def wants_mild(taste):
    taste = re.sub(r'\b(?:not|no) mild\b', '', taste.casefold())
    return bool(re.search(r'\b(?:mild|non[- ]spicy|not spicy|no (?:heat|spice|pepper)|without (?:heat|pepper))\b', taste))


def taste_conflict(recipe, preferences):
    if not wants_mild(preferences.taste):
        return False
    # A mild selection means no pepper heat, including optional additions in tips.
    text = ' '.join([*(x.name for x in recipe.ingredients), *recipe.steps, recipe.tips])
    text = re.sub(r'\b(?:without|omit|skip|no) (?:any )?(?:black |white )?pepper\b', '', text, flags=re.I)
    return bool(MILD_HEAT.search(text))


QUANTITY = r'(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)'
UNIT = r'(?:tablespoons?|teaspoons?|tbsp|tsp|milliliters?|ml|grams?|g|cups?)'


def measured_quantity(number, unit):
    parts = number.split()
    try:
        amount = sum(float(Fraction(x)) for x in parts)
    except (ValueError, ZeroDivisionError):
        return None
    unit = unit.casefold()
    if unit in {'g','gram','grams'}:
        return amount, 'mass'
    factor = 15 if unit.startswith(('tbsp','tablespoon')) else 5 if unit.startswith(('tsp','teaspoon')) else 240 if unit.startswith('cup') else 1
    return amount * factor, 'volume'


def pantry_quantity_conflict(recipe):
    """Check explicit split allocations, without guessing quantities from vague actions."""
    oils = [x for x in recipe.ingredients if re.search(r'\boil\b', x.name, re.I)]
    for item in recipe.ingredients:
        if not re.search(r'\b(?:oil|salt|sugar|soy sauce|vinegar)\b', item.name, re.I):
            continue
        listed = re.fullmatch(rf'\s*({QUANTITY})\s*({UNIT})\s*', item.amount, re.I)
        if not listed:
            continue
        allowed = measured_quantity(*listed.groups())
        if allowed is None:
            continue
        names = [re.escape(item.name)]
        if re.search(r'\boil\b', item.name, re.I) and len(oils) == 1:
            names += ['oil', 'cooking oil']
        pattern = re.compile(rf'\b({QUANTITY})\s*({UNIT})\s+(?:of\s+)?(?:{"|".join(names)})\b', re.I)
        used = 0
        for step in recipe.steps:
            for match in pattern.finditer(step):
                if re.search(r'(?:reserve|set aside|measure out|keep)\s*$', step[:match.start()], re.I):
                    continue
                value = measured_quantity(match.group(1), match.group(2))
                if value and value[1] == allowed[1]:
                    used += value[0]
        if used > allowed[0] * 1.05:
            return True
    return False


def consistency_issues(recipe, preferences):
    issues = []
    keys = [ingredient_key(x.name) for x in recipe.ingredients]
    if len(keys) != len(set(keys)):
        issues.append('duplicate_ingredients')
    normalized = [re.sub(r'[^a-z0-9 ]', '', re.sub(r'^\s*(?:step\s*)?\d+[.):]?\s*', '', x.casefold())).strip() for x in recipe.steps]
    for index, step in enumerate(normalized):
        if not step:
            issues.append('empty_step')
        elif any(step == before or (len(step) > 35 and difflib.SequenceMatcher(None, step, before).ratio() > .94)
                 for before in normalized[:index]):
            issues.append('repeated_steps')
    steps = ' '.join(recipe.steps)
    # An already fried/boiled egg is a prepared ingredient: warm or assemble it,
    # rather than cracking/frying another egg that has not been listed.
    prepared_egg = any(re.search(r'\b(?:fried|hard[- ]boiled|soft[- ]boiled|poached|cooked) eggs?\b', x.name, re.I)
                       for x in recipe.ingredients)
    raw_egg = any(re.search(r'\beggs?\b', x.name, re.I) and not re.search(r'\b(?:fried|boiled|poached|cooked)\b', x.name, re.I)
                  for x in recipe.ingredients)
    egg_target = r'\s+(?:(?:a|an|the|another|new|one|two|three|four|remaining|listed|raw|fresh|both|all|\d+)\s+){0,4}eggs?\b'
    fry_egg = r'\b(?:fry|fries|frying|poach|boil|crack|beat|scramble)' + egg_target
    if prepared_egg and not raw_egg and re.search(fry_egg, steps, re.I):
        issues.append('prepared_ingredient_recooked')
    egg_fry_steps = [x for x in recipe.steps if re.search(r'\b(?:fry|poach|scramble)' + egg_target, x, re.I)
                     and not re.search(r'\b(?:reheat|warm|batch|reserved|remaining|half)\b', x, re.I)]
    if len(egg_fry_steps) > 1:
        issues.append('repeated_egg_cooking')
    egg_counts = []
    for item in recipe.ingredients:
        if re.search(r'\beggs?\b', item.name, re.I):
            count = re.fullmatch(r'\s*(\d+)\s*(?:(?:large|medium|small|whole)\s*)?(?:eggs?)?\s*', item.amount, re.I)
            if count:
                egg_counts.append(int(count.group(1)))
    if egg_counts:
        for match in re.finditer(r'\b(\d+)\s+(?:(?:large|medium|small|whole|raw|fried|cooked)\s+)*eggs?\b', steps, re.I):
            if int(match.group(1)) > sum(egg_counts):
                issues.append('egg_quantity_conflict')
    if pantry_quantity_conflict(recipe):
        issues.append('pantry_quantity_conflict')
    if taste_conflict(recipe, preferences):
        issues.append('taste_conflict')
    return list(dict.fromkeys(issues))


REPAIR_HINTS = {
    'duplicate_ingredients': 'Combine duplicate ingredient entries; keep quantities and calories consistent.',
    'repeated_steps': 'Give each action once, in cooking order, without repeated instructions.',
    'prepared_ingredient_recooked': 'An already cooked ingredient must only be warmed or assembled. List raw eggs if they need frying; never add a second egg.',
    'repeated_egg_cooking': 'Cook the listed eggs once. Reuse the reserved cooked eggs for assembly rather than frying another egg.',
    'egg_quantity_conflict': 'The egg count in each step must not exceed the total number of eggs listed for the whole recipe.',
    'pantry_quantity_conflict': 'Sum ALL explicit oil and seasoning allocations across the steps. Their total cannot exceed the ingredient list; remaining oil must actually be left. Correct the quantities and calorie components together.',
    'taste_conflict': 'Mild means no black/white pepper, chili, hot sauces, or optional spicy garnishes; use non-hot aromatics.',
    'unlisted_step_ingredients': 'Every food in a step must be listed with a quantity, including garnishes.',
}
