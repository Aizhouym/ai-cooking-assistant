"""Local-first cooking assistant API."""

from __future__ import annotations

import base64
import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
import difflib
import io
import json
import os
import re
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.responses import FileResponse
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from PIL import Image, UnidentifiedImageError

from app.catalog import CATALOG_URL, catalog_countries, catalog_recipes, scaled_amount, usable_photo
from app.clarification import ambiguous_items, questions_for
from app.cuisines import canonical_cuisine, guidance as cuisine_guidance, origin_for_dish
from app import recipe_images
from app.ingredients import ingredient_key, PANTRY_STAPLES
from app.recipe_quality import consistency_issues, wants_mild, REPAIR_HINTS

ROOT = Path(__file__).resolve().parent.parent
MODEL_URL = os.getenv("QWEN_API_BASE", "http://127.0.0.1:8001/v1").rstrip("/")
MODEL_NAME = os.getenv("QWEN_MODEL", "Qwen/Qwen3.8-27B-FP8")
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

from app.jobs import jobs, owner_key


@asynccontextmanager
async def lifespan(app):
    jobs.start(recommend, RecommendRequest)
    yield
    await jobs.stop()


app = FastAPI(title="Cook Tonight", version="0.2.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")
logger = logging.getLogger("uvicorn.error")


@app.middleware("http")
async def trace_request(request: Request, call_next):
    request.state.request_id = uuid.uuid4().hex
    started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("request_failed id=%s path=%s", request.state.request_id, request.url.path)
        response = JSONResponse({"detail": "Something went wrong on the server. Your inputs are saved; please retry.",
                                 "request_id": request.state.request_id}, status_code=500)
    response.headers["X-Request-ID"] = request.state.request_id
    if request.url.path.startswith("/api/") and request.method != "GET":
        logger.info("request id=%s method=%s path=%s status=%s elapsed_ms=%s", request.state.request_id,
                    request.method, request.url.path, response.status_code, round((time.monotonic()-started)*1000))
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    messages = {'servings': 'Servings must be a whole number from 1 to 12.',
                'max_minutes': 'Maximum time must be a whole number from 10 to 240 minutes.',
                'max_extra_ingredients': 'Additional main ingredients must be a whole number from 0 to 5.'}
    fields = [{"field": ".".join(str(x) for x in e["loc"][1:]),
               "message": messages.get(str(e['loc'][-1]), e['msg'])} for e in exc.errors()]
    return JSONResponse({"detail": ' '.join(dict.fromkeys(x['message'] for x in fields)), "fields": fields,
                         "request_id": request.state.request_id}, status_code=422)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    return JSONResponse({"detail": exc.detail, "request_id": request.state.request_id}, status_code=exc.status_code)


class DishCandidate(BaseModel):
    name: str
    reason: str = ""


class Analysis(BaseModel):
    mode: Literal["dish", "pantry"]
    dish_candidates: list[DishCandidate] = Field(default_factory=list)
    visible_ingredients: list[str] = Field(default_factory=list)
    uncertain_items: list[str] = Field(default_factory=list)
    note: str = ""
    clarification_items: list[str] = Field(default_factory=list)
    clarification_questions: list[dict] = Field(default_factory=list)


class Preferences(BaseModel):
    servings: int = Field(default=2, ge=1, le=12, strict=True)
    max_minutes: int = Field(default=45, ge=10, le=240, strict=True)
    diet: Literal["any", "vegetarian", "vegan"] = "any"
    allergies: list[str] = Field(default_factory=list)
    excluded: list[str] = Field(default_factory=list)
    cuisine: str = Field(default="", max_length=80)
    taste: str = Field(default="", max_length=80)
    max_extra_ingredients: int = Field(default=3, ge=0, le=5, strict=True)
    equipment: list[Literal['stovetop', 'oven', 'steamer', 'microwave', 'blender', 'grill']] | None = None


class RecommendRequest(BaseModel):
    mode: Literal["dish", "pantry"]
    dish_name: str = Field(default="", max_length=100)
    ingredients: list[str] = Field(default_factory=list, max_length=40)
    preferences: Preferences = Field(default_factory=Preferences)


class RecipeIngredient(BaseModel):
    name: str
    amount: str
    availability: Literal['available','pantry','needed'] = 'needed'


class CalorieComponent(BaseModel):
    name: str
    kcal: float = Field(ge=0, le=10000)


class Recipe(BaseModel):
    title: str
    description: str
    cuisine: str = ""
    minutes: int = Field(ge=1, le=360)
    servings: int = Field(ge=1, le=12)
    ingredients: list[RecipeIngredient] = Field(min_length=1)
    steps: list[str] = Field(min_length=2)
    tips: str = ""
    available: list[str] = Field(default_factory=list)
    assumed_staples: list[str] = Field(default_factory=list)
    to_prepare: list[str] = Field(default_factory=list)
    calories_per_serving: int | None = Field(default=None, ge=0)
    calories_total: int | None = Field(default=None, ge=0)
    calorie_basis: str = ""
    calorie_components: list[CalorieComponent] = Field(default_factory=list)
    source_name: str = ""
    source_url: str = ""
    source_license: str = ""
    photo_url: str = ""
    photo_author: str = ""
    photo_license: str = ""
    source_id: str = ""
    match_reason: str = ""
    equipment: list[str] = Field(default_factory=list)
    illustration_key: str = ""
    consistency_checks: list[str] = Field(default_factory=list)
    method: str = ''
    image_prompt: str = ''
    image: dict = Field(default_factory=dict)


class RecipeBatch(BaseModel):
    recipes: list[Recipe]
    warnings: list[str] = Field(default_factory=list)
    trace: dict = Field(default_factory=dict)


def clean_items(items: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in items:
        item = re.sub(r"\s+", " ", raw.strip())[:80]
        if item and item.casefold() not in seen:
            result.append(item)
            seen.add(item.casefold())
    return result




def split_items(value: str) -> list[str]:
    return clean_items(re.split(r"[,;\n，、；]+|\s+and\s+(?=(?:some|a few|mixed|assorted)\b)", value, flags=re.I))


def parse_model_json(text: str) -> dict:
    """Accept plain JSON or a fenced object; discard Qwen thinking text."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("Model did not return JSON") from None
        value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("Model returned a non-object JSON value")
    return value


async def model_json(system: str, content: list[dict], max_tokens: int) -> dict:
    payload = {
        "model": MODEL_NAME,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.7,
        "top_p": 0.8,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        async with httpx.AsyncClient(timeout=180) as client:
            response = await client.post(f"{MODEL_URL}/chat/completions", json=payload)
        response.raise_for_status()
        answer = response.json()["choices"][0]["message"]["content"]
        return parse_model_json(answer)
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Qwen took too long to respond. Your inputs are saved; retry or choose a simpler request.") from exc
    except httpx.ConnectError as exc:
        raise HTTPException(503, "The local Qwen model is unavailable. Your inputs are saved. Retry when the model status is ready.") from exc
    except (httpx.HTTPStatusError, KeyError, IndexError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(502, "The local model returned an unreadable result. Please try again.") from exc


async def image_data_url(file: UploadFile) -> str:
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Images must be 10 MB or smaller.")
    try:
        image = Image.open(io.BytesIO(raw))
        if image.format not in {"JPEG", "PNG", "WEBP"}:
            raise ValueError("Unsupported image format")
        image = image.convert("RGB")
        image.thumbnail((1280, 1280))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=85)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(400, "Please upload a JPG, PNG, or WebP image.") from exc
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


@app.get("/")
async def index():
    return FileResponse(ROOT / "web" / "index.html")


@app.get("/api/health")
async def health():
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            response = await client.get(f"{MODEL_URL}/models")
        models = response.json().get("data", []) if response.status_code == 200 else []
        connected = any(item.get("id") == MODEL_NAME for item in models)
    except (httpx.HTTPError, ValueError, AttributeError):
        connected = False
    return {"app": "ok", "model_connected": connected, "model": MODEL_NAME,
            "catalog_recipes": len(catalog_recipes())}


@app.post("/api/analyze", response_model=Analysis)
async def analyze(
    mode: Literal["dish", "pantry"] = Form(...),
    text: str = Form(""),
    dish_name: str = Form(""),
    image: UploadFile | None = File(None),
):
    if len(text) > 3000 or len(dish_name) > 100:
        raise HTTPException(400, "Please keep the ingredient list under 3,000 characters and the dish name under 100.")
    if not image and not text.strip() and not dish_name.strip():
        raise HTTPException(400, "Please upload a photo or enter ingredients.")
    if mode == "dish" and not image and not dish_name.strip():
        raise HTTPException(400, "Please enter a dish name or upload a dish photo.")
    # A typed pantry list is already user-confirmed; no image call is needed.
    if not image:
        items = split_items(text)
        vague = ambiguous_items(items)
        return Analysis(mode=mode, visible_ingredients=[item for item in items if item not in vague],
                        clarification_items=vague, clarification_questions=questions_for(vague),
                        dish_candidates=[DishCandidate(name=dish_name.strip())] if mode == "dish" else [],
                        note="Confirm the ingredients you have. Required quantities will be shown in each recipe.")

    prompt = (
        "Analyze this dish photo. Suggest up to three possible dish names and list only ingredients that are clearly visible."
        if mode == "dish"
        else (
            "Analyze this fridge or ingredient photo. List only ingredients that are clearly visible and identifiable. "
            "dish_candidates must be empty. If the contents or labels of bottles, boxes, or jars cannot be read, "
            "do not guess; put those items in uncertain_items."
        )
    )
    prompt += (
        " Do not guess hidden ingredients, seasonings, or allergens. Put uncertain items in uncertain_items. "
        "Write every JSON string value in English, even if the user's note uses another language. "
        "Return only a JSON object in this format: "
        '{"dish_candidates":[{"name":"dish name","reason":"visible evidence"}],'
        '"visible_ingredients":["ingredient"],"uncertain_items":["uncertain item"],"note":"brief note"}. '
        f"User note: {text[:1000]}"
    )
    data_url = await image_data_url(image)
    data = await model_json(
        "You are a careful food photo assistant. Describe only what is visible in the photo. "
        "Use English for all values and return only the specified JSON, without Markdown.",
        [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": data_url}}],
        650,
    )
    try:
        result = Analysis(mode=mode, **data)
    except ValidationError as exc:
        raise HTTPException(502, "The model returned an invalid image analysis. Please try again.") from exc
    result.visible_ingredients = clean_items(result.visible_ingredients + split_items(text))
    result.clarification_items = ambiguous_items(result.visible_ingredients)
    result.clarification_questions = questions_for(result.clarification_items)
    result.visible_ingredients = [item for item in result.visible_ingredients if item not in result.clarification_items]
    result.uncertain_items = clean_items(result.uncertain_items)
    result.dish_candidates = result.dish_candidates[:3] if mode == "dish" else []
    return result


ALLERGENS = {
    "peanuts": ("peanut", "groundnut"),
    "tree nuts": ("walnut", "almond", "cashew", "pistachio", "hazelnut", "pecan", "macadamia", "tree nut"),
    "dairy": ("milk", "cream", "cheese", "butter", "yogurt", "yoghurt", "ghee", "dairy"),
    "eggs": ("egg", "mayonnaise"),
    "fish": ("fish", "anchovy", "salmon", "tuna", "cod"),
    "shellfish": ("shrimp", "prawn", "crab", "oyster", "clam", "scallop", "lobster", "mussel", "shellfish"),
    "soy": ("soy", "tofu", "tempeh", "miso", "edamame"),
    "sesame": ("sesame", "tahini"),
    "wheat": ("wheat", "flour", "bread", "pasta", "noodle", "couscous", "semolina"),
}
MEAT_TERMS = ("chicken", "pork", "beef", "lamb", "turkey", "duck", "fish", "shrimp", "prawn", "crab", "bacon", "ham", "sausage", "meat")
ANIMAL_TERMS = MEAT_TERMS + ALLERGENS["dairy"] + ALLERGENS["eggs"] + ("honey",)


def contains_term(text: str, terms: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<![a-z]){re.escape(term.casefold())}(?:s|es)?(?![a-z])", text.casefold()) for term in terms)


def forbidden_terms(preferences: Preferences) -> list[tuple[str, ...]]:
    groups: list[tuple[str, ...]] = []
    for restriction in clean_items(preferences.allergies + preferences.excluded):
        lower = restriction.casefold()
        matched = [terms for name, terms in ALLERGENS.items() if contains_term(lower, (name,)) or contains_term(lower, terms)]
        groups.extend(matched or [(restriction,)])
    if preferences.diet == "vegetarian":
        groups.append(MEAT_TERMS)
    elif preferences.diet == "vegan":
        groups.append(ANIMAL_TERMS)
    return groups


def usable_inventory(ingredients: list[str], preferences: Preferences) -> list[str]:
    """Do not present incompatible inventory to the model as ingredients it should use."""
    groups = forbidden_terms(preferences)
    return [name for name in ingredients if not any(contains_term(name, group) for group in groups)]


def recipe_is_allowed(recipe: Recipe, preferences: Preferences) -> bool:
    content = " | ".join([
        recipe.title,
        recipe.description,
        *(item.name for item in recipe.ingredients),
        *recipe.steps,
        recipe.tips,
    ])
    return not any(contains_term(content, group) for group in forbidden_terms(preferences))


METHODS = [
    ("soup", r"\b(?:soup|stew|broth)\b"), ("steam", r"\bsteam(?:ed|ing)?\b"),
    ("omelet", r"\bomele(?:t|tte)s?\b"), ("bake", r"\b(?:bak(?:e|ed|ing)|roast(?:ed|ing)?)\b"),
    ("grill", r"\b(?:grill(?:ed|ing)?|skewers?|kebab)\b"), ("salad", r"\bsalad\b"),
    ("pan", r"\b(?:stir[- ]?fr(?:y|ied)|scrambl(?:e|ed)|skillet|fry|fried|saute|sauté)\b"),
]


def cooking_method(recipe: Recipe) -> str:
    for name, pattern in METHODS:
        if re.search(pattern, recipe.title, re.I):
            return name
    for name, pattern in METHODS:
        if re.search(pattern, " ".join(recipe.steps), re.I):
            return name
    return "other"


def near_duplicate(a: Recipe, b: Recipe) -> bool:
    if a.title.casefold() == b.title.casefold():
        return True
    keys = lambda recipe: {ingredient_key(item.name) for item in recipe.ingredients} - PANTRY_STAPLES
    left, right = keys(a), keys(b)
    overlap = len(left & right) / max(1, len(left | right))
    # A disclosed additional main ingredient changes the dish; titles alone do not.
    return overlap >= .8 and cooking_method(a) == cooking_method(b) and a.cuisine.casefold() == b.cuisine.casefold()


def equipment_for(recipe: Recipe) -> list[str]:
    text = " ".join([recipe.title, *recipe.steps]).casefold()
    equipment = []
    for name, pattern in [("oven", r"\boven\b|\bbak(?:e|ed|ing)\b|\broast(?:ed|ing)?\b"),
                          ("microwave", r"\bmicrowave\b"), ("blender", r"\bblender\b|\bfood processor\b"),
                          ("steamer", r"\bsteamer\b|\bsteam(?:ed|ing)?\b"),
                          ("grill", r"\bgrill(?:ed|ing)?\b")]:
        if re.search(pattern, text):
            equipment.append(name)
    # A baking pan/skillet is a vessel, not evidence of a burner. Actual frying,
    # simmering, or heating over a hob still requires a stovetop, even in a bake.
    heat_action = (re.search(r'\b(?:stovetop|burner|hob|wok|saucepan|boil|simmer|stir[- ]?fry|fry|sauté|saute|sear)\b', text)
                   or re.search(r'\b(?:pan|skillet|pot)\b[^.!?]{0,80}\b(?:over|on)\s+(?:(?:a|the)\s+)?(?:medium|low|high)\b', text)
                   or re.search(r'\b(?:heat|warm|cook)\b[^.!?]{0,65}\b(?:pan|skillet|pot)\b(?!\s+(?:in|into)\s+(?:the\s+)?oven)', text))
    if heat_action or (not equipment and re.search(r'\b(?:pan|skillet|pot)\b', text)):
        equipment.append('stovetop')
    return equipment


def equipment_allowed(recipe: Recipe, prefs: Preferences) -> bool:
    recipe.equipment = equipment_for(recipe)
    return prefs.equipment is None or set(recipe.equipment) <= set(prefs.equipment)


COMMON_STEP_INGREDIENTS = (
    ("salt", "about 1 g", r"\bsalt\b"),
    ("sugar", "about 3 g", r"\bsugar\b"),
    ("soy sauce", "about 5 mL", r"\bsoy sauce\b"),
    ("vinegar", "about 5 mL", r"\bvinegar\b"),
    ("water", "amount used in the steps", r"\bwater\b"),
)

STEP_FOOD_TERMS = (
    r"\btomato(?:es)?\b", r"\beggs?\b", r"\bonions?\b", r"\bcarrots?\b", r"\bgarlic\b", r"\bspinach\b", r"\bbroccoli\b",
    r"\bmushrooms?\b", r"\bzucchini\b", r"\bcelery\b", r"\bpotato(?:es)?\b", r"\bpeas?\b",
    r"\bbeans?\b", r"\bcorn\b", r"\bcabbage\b", r"\blettuce\b", r"\bcucumbers?\b",
    r"\bpeppers?\b", r"\bparsley\b", r"\bcilantro\b", r"\bbasil\b", r"\bginger\b",
    r"\bscallions?\b", r"\bchives?\b", r"\bleeks?\b", r"\beggplants?\b", r"\basparagus\b", r"\bcauliflower\b",
    r"\bchickpeas?\b", r"\blentils?\b", r"\bavocados?\b", r"\bcoconut\b", r"\bquinoa\b",
    r"\brice\b", r"\bpasta\b", r"\bbread\b", r"\bflour\b", r"\bmilk\b", r"\bcheese\b", r"\bbutter\b", r"\bbroth\b", r"\bstock\b",
    r"\bchicken\b", r"\bbeef\b", r"\bpork\b", r"\bfish\b", r"\bshrimp\b", r"\btofu\b", r"\bnoodles?\b",
)
GENERIC_STEP_FOOD_TERMS = (r"\bvegetables?\b", r"\bgreens?\b", r"\bherbs?\b", r"\bseasonings?\b")


def unlisted_foods_in_text(text: str, names: str) -> list[str]:
    # Common aliases are not additional foods. In particular, vegetable oil is not a vegetable.
    def normalized(value):
        value = re.sub(r"\bvegetable oil\b", "oil", value, flags=re.I)
        value = re.sub(r"\b(?:spring|green) onions?\b", "scallions", value, flags=re.I)
        value = re.sub(r"\bcapsicums?\b", "pepper", value, flags=re.I)
        value = re.sub(r"\b(?:spaghetti|penne|linguine|fettuccine|macaroni)\b", "pasta", value, flags=re.I)
        value = re.sub(r"\b(?:pecorino(?: romano)?|parmesan|mozzarella|cheddar)\b", "cheese", value, flags=re.I)
        return value
    text, names = normalized(text), normalized(names)
    missing = [re.search(term, text, re.I).group() for term in STEP_FOOD_TERMS
               if re.search(term, text, re.I) and not re.search(term, names, re.I)]
    groups = {
        'vegetable': r'\b(?:tomato(?:es)?|onions?|carrots?|spinach|broccoli|zucchini|celery|potato(?:es)?|peas?|cabbage|lettuce|cucumbers?|mushrooms?|eggplants?|asparagus|cauliflower|bell pepper)\b',
        'green': r'\b(?:spinach|kale|lettuce|chard|cabbage)\b',
        'herb': r'\b(?:basil|parsley|cilantro|oregano|thyme|rosemary|chives?)\b',
        'seasoning': r'\b(?:salt|pepper|paprika|cumin|turmeric|chili|chilli|cayenne|soy sauce|sugar|vinegar)\b',
    }
    for term in GENERIC_STEP_FOOD_TERMS:
        if re.search(term, names, re.I):
            continue
        for match in re.finditer(term, text, re.I):
            group = match.group().casefold().removesuffix('s')
            # "the roasted vegetables" refers to the named tomatoes/onions;
            # "some vegetables" or "tomatoes and vegetables" still invents food.
            definite = re.search(r'\b(?:the|these|those|prepared|reserved|chopped|diced|roasted|cooked|sauteed|sautéed)(?:\s+(?:listed|prepared|reserved|chopped|diced|roasted|cooked|sauteed|sautéed))*\s+$', text[:match.start()], re.I)
            if not (definite and re.search(groups.get(group, r'(?!)'), names, re.I)):
                missing.append(match.group())
    return list(dict.fromkeys(missing))


def unlisted_food_in_text(text: str, names: str) -> bool:
    return bool(unlisted_foods_in_text(text, names))


def unlisted_step_ingredients(recipe: Recipe) -> bool:
    """Reject cooking steps that use foods absent from the ingredient list."""
    steps = " ".join(recipe.steps)
    names = " ".join(item.name for item in recipe.ingredients)
    return unlisted_food_in_text(steps, names)


def remove_unlisted_tip_ingredients(recipe: Recipe) -> None:
    """Optional tips cannot quietly introduce an extra shopping item."""
    names = " ".join(item.name for item in recipe.ingredients)
    if unlisted_food_in_text(recipe.tips, names):
        recipe.tips = ""


def complete_common_ingredients(recipe: Recipe) -> None:
    """Keep common seasonings mentioned in steps visible in the shopping list."""
    steps = " ".join(recipe.steps)
    names = " ".join(item.name for item in recipe.ingredients)
    cooking_text = f"{recipe.title} {steps}".casefold()
    if (re.search(r"\b(?:fry|fried|frying|stir[- ]?fry|sauté|saute|sear|oil)\b", cooking_text)
            and not re.search(r"\b(?:oil[- ]?free|no oil|without oil|dry pan|dry[- ]?fry)\b", cooking_text)):
        if not re.search(r"\boil\b", names.casefold()):
            recipe.ingredients.append(RecipeIngredient(name="cooking oil", amount="1–2 tsp (5–10 mL)"))
            names += " cooking oil"
    for name, amount, pattern in COMMON_STEP_INGREDIENTS:
        if re.search(pattern, steps, flags=re.IGNORECASE) and not re.search(pattern, names, flags=re.IGNORECASE):
            recipe.ingredients.append(RecipeIngredient(name=name, amount=amount))
            names += f" {name}"


CATALOG_STAPLE_IDS = {
    "salt", "oil", "oliveoil", "water", "sugar", "pepperflakes", "paprika",
    "cumin", "cinnamon", "turmeric", "oregano", "vinegar", "soy", "bayleaf",
    "thyme", "driedthyme", "chilipowder", "chilli", "chili", "vanilla",
}


def catalog_ingredient_keys(item: dict) -> set[str]:
    keys = {ingredient_key(item["id"]), ingredient_key(item["name"]["en"])}
    if item["id"] in {"eggyolk", "yolks"}:
        keys.add("egg")
    if item["id"] in {"spring", "springonion"}:
        keys.update({"spring onion", "green onion", "scallion"})
    return keys


def catalog_is_staple(item: dict) -> bool:
    key = ingredient_key(item["name"]["en"])
    return (key in PANTRY_STAPLES or item["id"] in CATALOG_STAPLE_IDS
            or bool(re.search(r"\b(?:salt|black pepper|white pepper|cumin|paprika|oregano|thyme|turmeric|cinnamon|vanilla)\b", key)))


def catalog_recipe(record: dict, servings: int, allowed_keys: set[str]) -> Recipe | None:
    minutes = record["prepMinutes"] + record["cookMinutes"]
    if not 1 <= minutes <= 360 or not record.get("ingredients") or len(record.get("steps", [])) < 2:
        return None
    base_servings = record["baseServings"]
    if not base_servings:
        return None
    ingredients = [RecipeIngredient(name=item["name"]["en"], amount=scaled_amount(item, servings, base_servings))
                   for item in record["ingredients"]]
    photo = record.get("photo") if usable_photo(record.get("photo")) else None
    per_serving = round(record["nutritionPerServing"]["calories"])
    country = next((country for country in catalog_countries() if country["code"] == record["country"]), None)
    recipe = Recipe(
        title=record["name"]["en"], description=record["summary"]["en"],
        cuisine=country["cuisine"]["en"].removesuffix(" cuisine") if country else "",
        minutes=minutes, servings=servings,
        ingredients=ingredients, steps=[step["text"]["en"] for step in record["steps"]],
        calories_per_serving=per_serving, calories_total=per_serving * servings,
        calorie_basis="UniTools estimate, scaled by servings", source_name="UniTools",
        source_url=CATALOG_URL, source_license="CC BY-SA 4.0",
        photo_url=photo["url"] if photo else "", photo_author=photo["author"] if photo else "",
        photo_license=photo["license"] if photo else "",
        source_id=record["slug"],
    )
    for item, source in zip(recipe.ingredients, record["ingredients"]):
        if catalog_ingredient_keys(source) & allowed_keys:
            recipe.available.append(item.name)
        elif catalog_is_staple(source):
            recipe.assumed_staples.append(item.name)
        else:
            recipe.to_prepare.append(item.name)
    return recipe


def catalog_matches(request: RecommendRequest, allowed_keys: set[str]) -> list[Recipe]:
    candidates: list[tuple[float, Recipe]] = []
    dish_name = request.dish_name.casefold().strip()
    cuisine = canonical_cuisine(request.preferences.cuisine).casefold()
    matching_countries = {
        country["code"] for country in catalog_countries()
        if cuisine and any(cuisine in country[field]["en"].casefold() for field in ("name", "cuisine"))
    }
    if cuisine and not matching_countries:
        return []
    for record in catalog_recipes():
        minutes = record["prepMinutes"] + record["cookMinutes"]
        if minutes > request.preferences.max_minutes:
            continue
        if matching_countries and record["country"] not in matching_countries:
            continue
        if request.preferences.diet != "any" and request.preferences.diet not in record.get("diets", []):
            continue
        if dish_name:
            title = record["name"]["en"].casefold()
            similarity = difflib.SequenceMatcher(None, dish_name, title).ratio()
            tokens = set(re.findall(r"[a-z]+", dish_name))
            title_tokens = set(re.findall(r"[a-z]+", title))
            overlap = len(tokens & title_tokens) / max(1, len(tokens))
            if similarity < 0.65 and overlap < 0.7:
                continue
        else:
            similarity = 0.0
        recipe = catalog_recipe(record, request.preferences.servings, allowed_keys)
        if (not recipe or not recipe_is_allowed(recipe, request.preferences)
                or not equipment_allowed(recipe, request.preferences)
                or consistency_issues(recipe, request.preferences)):
            continue
        if len(recipe.to_prepare) > request.preferences.max_extra_ingredients:
            continue
        if request.mode == "pantry":
            used_keys = set().union(*(catalog_ingredient_keys(item) & allowed_keys for item in record["ingredients"]))
            main_matched = len(used_keys - PANTRY_STAPLES)
            required_overlap = min(2, len(allowed_keys - PANTRY_STAPLES))
            if (main_matched < 1
                    or (main_matched < required_overlap and not recipe.to_prepare)):
                continue
            score = 15 * main_matched - 5 * len(recipe.to_prepare) + (2 if recipe.photo_url else 0)
            score -= minutes / 100
        else:
            score = 30 * similarity - 2 * len(recipe.to_prepare) + (2 if recipe.photo_url else 0)
        candidates.append((score, recipe))
        recipe.match_reason = f"Uses {len(recipe.available)} confirmed ingredient(s); needs {len(recipe.to_prepare)} additional main ingredient(s)."
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return [recipe for _, recipe in candidates]


AI_CALORIE_REFERENCE = {
    "egg": 72, "tomato": 22, "carrot": 25, "onion": 44, "potato": 130,
    "water": 0, "salt": 0, "pepper": 2, "black pepper": 2,
}


def simple_calorie_estimate(item: RecipeIngredient) -> float | None:
    """Small fallback for familiar quantities when Qwen omits an ingredient from its breakdown."""
    key = ingredient_key(item.name)
    amount = item.amount.casefold().replace("½", "0.5").replace("¼", "0.25")
    match = re.search(r"\d+(?:\.\d+)?(?:/\d+)?", amount)
    quantity = 1.0
    if match:
        raw = match.group()
        quantity = (float(raw.split("/")[0]) / float(raw.split("/")[1])) if "/" in raw else float(raw)
    if key in {"oil", "vegetable oil", "olive oil", "canola oil", "sunflower oil"}:
        if "tbsp" in amount or "tablespoon" in amount:
            return round(120 * quantity)
        if "tsp" in amount or "teaspoon" in amount:
            return round(40 * quantity)
        if "ml" in amount:
            return round(8 * quantity)
        return None
    if key == "sugar":
        return round(quantity * (4 if " g" in amount else 48 if "tbsp" in amount else 16))
    if key == "soy sauce":
        return round(quantity * (0.6 if "ml" in amount else 5))
    if key == "vinegar":
        return round(quantity * (0.2 if "ml" in amount else 1))
    if key in AI_CALORIE_REFERENCE:
        if " g" in amount and key not in {"water", "salt"}:
            return None
        return round(AI_CALORIE_REFERENCE[key] * quantity)
    return None


def finish_ai_calories(recipe: Recipe) -> bool:
    ingredient_keys = {ingredient_key(item.name) for item in recipe.ingredients}
    components: dict[str, CalorieComponent] = {}
    for line in recipe.calorie_components:
        key = ingredient_key(line.name)
        if key in ingredient_keys and key not in components:
            components[key] = line
    for item in recipe.ingredients:
        key = ingredient_key(item.name)
        if key not in components:
            kcal = simple_calorie_estimate(item)
            if kcal is None:
                return False
            components[key] = CalorieComponent(name=item.name, kcal=kcal)
    total = round(sum(line.kcal for line in components.values()))
    if not 20 <= total <= 5000 * recipe.servings:
        return False
    recipe.calorie_components = [components[ingredient_key(item.name)] for item in recipe.ingredients]
    recipe.calories_total = total
    recipe.calories_per_serving = round(total / recipe.servings)
    recipe.calorie_basis = "AI estimate from ingredient quantities"
    recipe.source_name = "Cook Tonight AI"
    return True


def build_recipe_instruction(request_data: dict, generation_count: int) -> str:
    target = canonical_cuisine(request_data.get("cuisine", ""))
    dish_rule = (
        "In dish mode, create a clearly named alternative in the SELECTED cuisine using the original dish as inspiration. "
        "The original dish belongs to a different cuisine. Explain the adaptation in the description; do not pretend it is the original dish. "
        if request_data.get("adapt_to_cuisine") else
        "In dish mode, keep the confirmed dish identity and give your version a distinct title such as Quick [dish name]. "
    )
    schema = json.dumps({"recipes": [{"title": "dish name", "description": "brief description", "cuisine": target or "country or tradition",
        "minutes": 20, "servings": request_data.get("servings", 2), "ingredients": [{"name": "ingredient", "amount": "quantity"}],
        "steps": ["first step", "second step"], "tips": "optional tip", "calorie_components": [{"name": "ingredient", "kcal": 100}],
        "image_prompt": "A concise description of the actual finished dish, using exactly these ingredients and this cooking method."}]})
    equipment_rule = ''
    if request_data.get('available_equipment') == ['oven']:
        equipment_rule = (
            'OVEN ONLY: there is no stovetop, burner, microwave, or other appliance. Do not fry, saute, boil, '
            'or heat a skillet over a flame before baking. Roast vegetables directly in a baking dish first, '
            'then add beaten eggs and bake until fully set. A simple breakfast egg bake needs no milk or cheese. '
            'A baking dish or baking pan is allowed. Return one good recipe rather than forcing variety. '
        )
    return (
        f"Create up to {generation_count} practical, familiar recipes for home cooking. Write every title, description, ingredient, amount, step, and tip in English. "
        + dish_rule +
        "If the user selected a cuisine, every recipe must genuinely fit that country's cooking tradition. Do not merely add a country name to an unrelated dish. "
        "When no cuisine is selected, offer different country traditions when the available ingredients allow it. Do not force an inauthentic dish just to add variety. "
        "Prioritize dishes that use the user's available_ingredients as their main ingredients. Never add an unlisted vegetable, protein, grain, or other main ingredient if a practical version can be made without it. "
        "Use a compatible subset of the inventory; you do not have to use every item. Omit ingredients that do not fit the selected cuisine rather than forcing an unrelated rice bowl or stir-fry. "
        "You may use small amounts of ordinary cooking oil, water, and common seasonings; these will be shown separately as pantry basics to check. "
        "If another main ingredient is genuinely needed, list it explicitly with an amount in ingredients so the user can see what to buy. Never hide an extra ingredient in a step, tip, title, or description. "
        "Use fewer recipes when the supplied ingredients cannot support distinct dishes. If no practical recipe is possible, return an empty recipes array. "
        "A simple single-main-ingredient dish is acceptable when practical. Dietary restrictions always take priority over inventory. "
        "Strictly respect allergies, excluded ingredients, diet, and time limits. If unsure whether a recipe is safe, omit it. "
        "Do not refer to disallowed foods even as a comparison in recipe titles, descriptions, or tips. "
        "List every ingredient used in the steps with a specific amount. Give concrete actions and approximate timing. "
        "Before returning, audit ingredients, steps, quantities, and preferences together. Each action happens once in logical order. "
        "The SUM of all explicit oil and seasoning portions used across the steps must equal their listed totals. Never drizzle 'remaining' oil after using the full amount. Update calorie components to match the total quantities. "
        "If an ingredient is already fried, boiled, or cooked, only warm or assemble it; never instruct cooking another one. "
        "For example, bibimbap uses ONE listed egg per serving: either list raw eggs and fry them once, or list fried eggs and add them during assembly. "
        "For mild or non-spicy requests, omit black pepper, white pepper, chili, hot sauces, and optional spicy tips. "
        "In the steps, use the listed ingredient names; never write vague terms such as 'vegetables' or 'seasonings'. "
        "For multiple recipes, vary the cooking method and country tradition only when the ingredients genuinely allow it. "
        "Never exceed max_extra_ingredients additional main ingredients per recipe. Zero means use only the confirmed main ingredients and pantry basics. "
        "If available_equipment is a list, use only equipment in that list; an empty list means no cooking appliances. "
        + equipment_rule +
        "Set each recipe's cuisine field to its country or cooking tradition in English. If a cuisine was selected, use that exact value. "
        "For EVERY recipe, add calorie_components with one entry per ingredient: name must match the ingredient name, kcal is the estimated calories for the ENTIRE listed quantity in the whole recipe, not one serving. Include cooking oil and seasonings, even if their kcal is zero. Do not invent a calorie value without considering the stated quantity. "
        "For the SAME recipe, write image_prompt in at most 80 words describing the final cooked appearance at rest. Use static food shapes, textures and colours; do not explain how it was made or mention pouring, drizzling, stirring, lifting or other cooking actions. Use only ingredients actually listed in that recipe, no additional garnish, sides, cheese, herbs, or comparisons to other foods. Describe the cooked shape and texture produced by the steps: beaten eggs baked as a mixture are a set golden bake, not separately fried whole eggs. The image prompt must not describe a different dish. "
        "Avoid near-duplicates. Return only a JSON object in this format: "
        f"{schema} "
        f"Selected cuisine guidance: {cuisine_guidance(target) if target else 'Explore compatible traditions.'} "
        f"User preferences: {json.dumps(request_data, ensure_ascii=False)}"
    )


def kitchen_fallbacks(request: RecommendRequest, allowed_keys: set[str]) -> list[Recipe]:
    """A bounded, authored pantry recipe when model candidates all fail checks."""
    prefs = request.preferences
    if (request.mode != 'pantry' or prefs.cuisine != 'American'
            or not {'egg','tomato','onion'} <= allowed_keys
            or prefs.max_minutes < 40 or prefs.servings > 6
            or (prefs.equipment is not None and 'oven' not in prefs.equipment)):
        return []
    n = prefs.servings
    spicy = bool(re.search(r'\b(?:spicy|hot|heat)\b', prefs.taste, re.I)) and not wants_mild(prefs.taste)
    ingredients = [RecipeIngredient(name='eggs',amount=str(2*n)),
                   RecipeIngredient(name='tomatoes',amount=str(n)),
                   RecipeIngredient(name='onion',amount=f'{n/4:g}'),
                   RecipeIngredient(name='canola oil',amount=f'{n/2:g} tsp'),
                   RecipeIngredient(name='salt',amount=f'{n/8:g} tsp')]
    spice = ''
    components = []
    if spicy:
        ingredients.append(RecipeIngredient(name='cayenne pepper',amount=f'{n/8:g} tsp'))
        components.append(CalorieComponent(name='cayenne pepper',kcal=max(1,round(n/2))))
        spice = f' and {n/8:g} tsp cayenne pepper'
    recipe = Recipe(title=('Spicy ' if spicy else '')+'Tomato and Onion Breakfast Bake',
        description='An American-style oven breakfast with soft tomatoes, onion, and baked eggs.',
        cuisine='American',minutes=40,servings=n,ingredients=ingredients,calorie_components=components,
        steps=[f'Preheat the oven to 375°F (190°C). Coat a shallow baking dish with all {n/2:g} tsp canola oil.',
               f'Finely dice the {n:g} tomatoes and {n/4:g} onion. Spread them in the baking dish and roast for 12 minutes, until softened.',
               f'Whisk all {2*n} eggs with {n/8:g} tsp salt{spice}. Pour the egg mixture over the roasted tomatoes and onion.',
               'Bake for 18–20 minutes, until the center is fully set and no liquid egg remains. Rest for 3 minutes.',
               f'Cut into {n} equal portions and serve.'],
        tips='Use a shallow dish so the eggs cook evenly. Check the center before serving.')
    if (not recipe_is_allowed(recipe,prefs) or consistency_issues(recipe,prefs)
            or unlisted_step_ingredients(recipe) or not equipment_allowed(recipe,prefs)
            or not finish_ai_calories(recipe)):
        return []
    recipe.source_name='Cook Tonight Kitchen'
    recipe.calorie_basis='Estimate from ingredient quantities'
    recipe.available=[x.name for x in ingredients if ingredient_key(x.name) in allowed_keys]
    recipe.assumed_staples=[x.name for x in ingredients if ingredient_key(x.name) not in allowed_keys]
    recipe.match_reason='Uses your confirmed main ingredients and only an oven; pantry basics are listed separately.'
    return [recipe]


async def queue_recipe_images(recipes: list[Recipe]):
    """Queue images once on the server, using each finalized recipe's own key."""
    if os.getenv('COOK_AUTO_IMAGES', '1') != '1':
        return
    async with httpx.AsyncClient(timeout=5) as client:
        async def queue(recipe):
            if recipe.source_name == 'UniTools' and recipe.photo_url:
                return
            try:
                response = await client.post('http://127.0.0.1:8002/generate/'+recipe.illustration_key)
                response.raise_for_status()
                recipe.image = {'key':recipe.illustration_key,**response.json()}
            except httpx.HTTPError:
                logger.warning('recipe_image_queue_deferred key=%s',recipe.illustration_key)
        await asyncio.gather(*(queue(recipe) for recipe in recipes))


@app.post("/api/recommend", response_model=RecipeBatch)
async def recommend(request: RecommendRequest):
    ingredients = clean_items(request.ingredients)
    if ambiguous_items(ingredients):
        raise HTTPException(422, "Please name the specific vegetables or other ingredients before generating recipes.")
    if request.mode == "dish" and not request.dish_name.strip():
        raise HTTPException(400, "Please confirm the dish name first.")
    if request.mode == "pantry" and not ingredients:
        raise HTTPException(400, "Please confirm at least one ingredient you have.")
    prefs = request.preferences.model_copy(update={"cuisine": canonical_cuisine(request.preferences.cuisine)})
    request = request.model_copy(update={"preferences": prefs})
    dish_origin = origin_for_dish(request.dish_name, catalog_recipes()) if request.mode == "dish" else ""
    adapting = bool(prefs.cuisine and dish_origin and dish_origin != prefs.cuisine)
    usable = usable_inventory(ingredients, prefs)
    request_data = {
        "mode": request.mode,
        "dish_name": request.dish_name.strip(),
        "available_ingredients": usable,
        "servings": prefs.servings,
        "max_minutes": prefs.max_minutes,
        "diet": prefs.diet,
        "allergies": clean_items(prefs.allergies),
        "excluded": clean_items(prefs.excluded),
        "cuisine": prefs.cuisine[:80],
        "taste": prefs.taste[:80],
        "mild_rule": "No pepper heat, chili, hot sauces, or optional spicy garnishes." if wants_mild(prefs.taste) else "",
        "max_extra_ingredients": prefs.max_extra_ingredients,
        "available_equipment": prefs.equipment,
        "pantry_seasonings_to_check": sorted(PANTRY_STAPLES),
        "original_dish_cuisine": dish_origin,
        "adapt_to_cuisine": adapting,
    }
    count = 2 if request.mode == "dish" else 5
    allowed_keys = {ingredient_key(name) for name in usable}
    catalog_options = catalog_matches(request, allowed_keys)
    ready_catalog = [recipe for recipe in catalog_options if not recipe.to_prepare]
    catalog_limit = 1 if request.mode == "dish" else 2
    chosen_catalog = (ready_catalog or catalog_options)[:catalog_limit]
    generation_count = 1 if request.mode == "dish" or prefs.equipment == ['oven'] else 3
    instruction = build_recipe_instruction(request_data, generation_count)
    candidates: list[Recipe] = []
    warnings: list[str] = ([f"{request.dish_name} is usually {dish_origin}. These {prefs.cuisine} alternatives are adaptations, so their names and methods differ from the original."] if adapting else [])
    rejected: dict[str, int] = {}
    rejection_details: list[dict] = []
    def reject(reason):
        rejected[reason] = rejected.get(reason, 0) + 1
    for attempt in range(2):
        try:
            data = await model_json(
                "You are a careful, practical home cooking assistant. Prefer the user's main ingredients; disclose every additional main ingredient. "
                "Estimate calories for each complete ingredient quantity. Write all output in English and return only parseable JSON.",
                [{"type": "text", "text": instruction}],
                4400 if generation_count > 1 else 1800,
            )
        except HTTPException as exc:
            if catalog_options or kitchen_fallbacks(request, allowed_keys):
                warnings.append("Qwen could not finish this request. Showing a matching kitchen or library recipe; you can retry for AI ideas.")
                break
            raise
        try:
            batch = RecipeBatch.model_validate(data)
        except ValidationError as exc:
            if catalog_options or kitchen_fallbacks(request, allowed_keys):
                warnings.append("Qwen returned an incomplete recipe. Showing matching library recipes instead.")
                break
            raise HTTPException(502, "The model returned an incomplete recipe. Please try again.") from exc

        for recipe in batch.recipes[:generation_count]:
            # Model-provided source/photo/availability metadata is not trusted.
            recipe.photo_url = recipe.photo_author = recipe.photo_license = recipe.source_url = recipe.source_license = recipe.source_id = ""
            complete_common_ingredients(recipe)
            remove_unlisted_tip_ingredients(recipe)
            recipe.consistency_checks = []
            recipe.image = {}
            problems = consistency_issues(recipe, prefs)
            unlisted = unlisted_foods_in_text(' '.join(recipe.steps), ' '.join(x.name for x in recipe.ingredients))
            if unlisted: problems.append("unlisted_step_ingredients")
            if recipe.minutes > prefs.max_minutes: problems.append("time_limit")
            if recipe.servings != prefs.servings: problems.append("servings")
            if not recipe_is_allowed(recipe, prefs): problems.append("diet_or_avoidance")
            if problems:
                for problem in problems: reject(problem)
                detail = {'title': recipe.title, 'reasons': problems, 'unlisted_foods': unlisted}
                rejection_details.append(detail)
                logger.info("recipe_candidate_rejected details=%s", detail)
                continue
            if prefs.cuisine and canonical_cuisine(recipe.cuisine).casefold() != prefs.cuisine.casefold():
                reject("cuisine")
                continue
            if prefs.cuisine:
                recipe.cuisine = prefs.cuisine
            if (prefs.cuisine in {"American", "Italian", "Mexican"}
                    and re.search(r"\b(?:stir[- ]?fry|fried rice|egg[- ]?drop)\b", recipe.title, re.I)):
                reject("cuisine_method_mismatch")
                continue
            recipe.available = [item.name for item in recipe.ingredients if ingredient_key(item.name) in allowed_keys]
            recipe.assumed_staples = [item.name for item in recipe.ingredients
                                      if ingredient_key(item.name) not in allowed_keys and ingredient_key(item.name) in PANTRY_STAPLES]
            recipe.to_prepare = [item.name for item in recipe.ingredients
                                 if ingredient_key(item.name) not in allowed_keys and ingredient_key(item.name) not in PANTRY_STAPLES]
            missing_equipment = set(equipment_for(recipe)) - set(prefs.equipment) if prefs.equipment is not None else set()
            if len(recipe.to_prepare) > prefs.max_extra_ingredients or missing_equipment:
                reason = 'equipment' if missing_equipment else 'shopping_limit'
                reject(reason)
                rejection_details.append({'title':recipe.title,'reason':reason,
                    'unavailable_equipment':sorted(missing_equipment),'additional_ingredients':recipe.to_prepare})
                logger.info('recipe_candidate_rejected details=%s',rejection_details[-1])
                continue
            if request.mode == "pantry" and not recipe.available:
                continue
            if not finish_ai_calories(recipe):
                reject("calories")
                continue
            recipe.match_reason = f"Uses {len(recipe.available)} confirmed ingredient(s); {cooking_method(recipe)} method; all selected restrictions checked."
            if all(not near_duplicate(recipe, existing) for existing in candidates):
                candidates.append(recipe)
            else:
                reject("near_duplicate")
        if (len(candidates) >= generation_count
                or (any(not recipe.to_prepare for recipe in candidates) and len(batch.recipes) < generation_count)):
            break
        if attempt == 0:
            remaining = generation_count - len(candidates)
            used_titles = ", ".join(recipe.title for recipe in candidates)
            instruction = instruction.replace(f"Create up to {generation_count}", f"Create up to {remaining}", 1)
            instruction += (
                f" Give {remaining} additional distinct options. Do not repeat these titles or the same cooking method: {used_titles or 'none yet'}. "
                f"Previously rejected candidates: {json.dumps(rejected)}. Make a simpler genuine {prefs.cuisine or 'home-style'} dish that fixes those issues. "
                f"Specific problems to correct: {json.dumps(rejection_details[-6:])}. "
                + ' '.join(REPAIR_HINTS[reason] for reason in rejected if reason in REPAIR_HINTS) + ' ' +
                "Use the available main ingredients plus ordinary pantry basics where practical. "
                "If another main ingredient is needed, name it and its quantity in the ingredients list. "
                "Every ingredient must have a matching calorie_components entry for the whole recipe quantity."
            )
    fallback_options = kitchen_fallbacks(request, allowed_keys) if not candidates and not catalog_options else []
    selected = [recipe for recipe in chosen_catalog if not recipe.to_prepare]
    selected += fallback_options
    selected += sorted(candidates, key=lambda recipe: len(recipe.to_prepare))
    selected += [recipe for recipe in chosen_catalog if recipe.to_prepare]
    selected += [recipe for recipe in catalog_options if recipe not in chosen_catalog]
    if selected:
        unique: list[Recipe] = []
        for recipe in selected:
            if all(not near_duplicate(recipe, existing) for existing in unique):
                unique.append(recipe)
        for recipe in unique[:count]:
            recipe.consistency_checks = ['ingredient_list', 'step_order_and_repetition', 'prepared_ingredients', 'explicit_egg_and_pantry_allocations', 'selected_preferences']
            for item in recipe.ingredients:
                item.availability = 'available' if item.name in recipe.available else 'pantry' if item.name in recipe.assumed_staples else 'needed'
            recipe.method = cooking_method(recipe)
            # Never let an independently invented image description add food.
            if (unlisted_food_in_text(recipe.image_prompt, ' '.join(x.name for x in recipe.ingredients))
                    or recipe_images.caption_has_process(recipe.image_prompt)):
                recipe.image_prompt = ''
            recipe.image_prompt = recipe.image_prompt[:1200]
            recipe.illustration_key = recipe_images.prepare(recipe_images.ImageSpec.model_validate(recipe.model_dump()))
            recipe.image = {'key':recipe.illustration_key,**recipe_images.status(recipe.illustration_key)}
        await queue_recipe_images(unique[:count])
        return RecipeBatch(recipes=unique[:count], warnings=warnings, trace={
            "inventory_omitted_for_preferences": [name for name in ingredients if name not in usable],
            "catalog_matches": len(catalog_options), "reference_ids": [r.source_id for r in catalog_options[:8]],
            "requested_cuisine": prefs.cuisine, "dish_origin": dish_origin, "adapted": adapting,
            "rejected_ai": rejected, "rejection_details": rejection_details[-10:],
            "kitchen_recipe_used": bool(fallback_options), "selected": [{"title": r.title, "source_id": r.source_id,
                "source": r.source_name, "method": cooking_method(r), "reason": r.match_reason} for r in unique[:count]],
        })
    logger.info("no_recipe cuisine=%s rejected=%s catalog=%s", prefs.cuisine, rejected, len(catalog_options))
    raise HTTPException(422, f"I couldn't finish a checked {prefs.cuisine + ' ' if prefs.cuisine else ''}recipe that meets all your selections. Your ingredients are saved. Retry, or adjust the selected time/equipment. Add another main ingredient or allow more extras if you want more options.")


@app.post("/api/tasks", status_code=202)
async def create_task(payload: RecommendRequest, request: Request):
    owner = owner_key(request.headers.get("X-Kitchen-ID"))
    key = request.headers.get("Idempotency-Key", "")
    try:
        uuid.UUID(key)
    except ValueError:
        raise HTTPException(400, "A valid request number is required. Please retry.") from None
    if ambiguous_items(payload.ingredients):
        raise HTTPException(422, "Please clarify the specific ingredients first.")
    if payload.mode == "pantry" and not clean_items(payload.ingredients):
        raise HTTPException(400, "Please confirm at least one ingredient you have.")
    if payload.mode == "dish" and not payload.dish_name.strip():
        raise HTTPException(400, "Please confirm the dish name first.")
    return jobs.create(owner, key, payload)


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str, request: Request):
    return jobs.get(task_id, owner_key(request.headers.get("X-Kitchen-ID")))


@app.delete("/api/tasks/{task_id}")
async def cancel_task(task_id: str, request: Request):
    return jobs.cancel(task_id, owner_key(request.headers.get("X-Kitchen-ID")))


@app.get('/api/dish-context')
async def dish_context(dish_name: str = '', cuisine: str = ''):
    origin = origin_for_dish(dish_name[:100], catalog_recipes())
    target = canonical_cuisine(cuisine[:80])
    adapted = bool(origin and target and origin != target)
    return {'origin': origin, 'cuisine': target, 'adapted': adapted,
            'note': f'{dish_name[:100]} is usually {origin}. Selecting {target} creates a clearly labelled alternative using that cuisine\'s methods.' if adapted else ''}


@app.post('/api/recipe-images/prepare')
async def prepare_recipe_image(spec: recipe_images.ImageSpec):
    key = recipe_images.prepare(spec)
    return {'key': key, **recipe_images.status(key)}


@app.get('/api/recipe-images/{key}/status')
async def recipe_image_status(key: str):
    try:
        return recipe_images.status(key)
    except ValueError:
        raise HTTPException(404, 'Image not found') from None


@app.post('/api/recipe-images/{key}/generate')
async def start_recipe_image(key: str):
    try:
        recipe_images.validate_key(key)
    except ValueError:
        raise HTTPException(404, 'Image not found') from None
    if not (recipe_images.CACHE / f'{key}.spec.json').exists():
        raise HTTPException(404, 'Image specification not found')
    existing = recipe_images.status(key)
    if existing['status'] == 'ready':
        return existing
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.post(f'http://127.0.0.1:8002/generate/{key}')
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, 'The photo model is warming up or busy. Retry the photo in a moment.') from exc
    except httpx.HTTPError as exc:
        raise HTTPException(503, 'The photo service is restarting. Your recipe is ready; retry its photo shortly.') from exc


@app.get('/api/recipe-images/{key}')
async def recipe_image(key: str):
    try:
        recipe_images.validate_key(key)
    except ValueError:
        raise HTTPException(404, 'Image not found') from None
    path = recipe_images.CACHE / f'{key}.webp'
    info = recipe_images.status(key)
    if info['status'] != 'ready':
        raise HTTPException(404, 'The illustration is still being generated for this recipe.')
    if info.get('kind') == 'reference':
        return RedirectResponse(info['url'], status_code=307)
    return FileResponse(path, media_type='image/webp', headers={'Cache-Control': 'private, max-age=86400'})
