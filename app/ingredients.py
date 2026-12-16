"""Shared pantry classification and simple ingredient normalization."""
import re

INGREDIENT_DESCRIPTORS = {"a", "an", "the", "fresh", "ripe", "diced", "chopped", "sliced", "minced", "whole", "large", "medium", "small"}
IRREGULAR_INGREDIENT_PLURALS = {"tomatoes": "tomato", "potatoes": "potato", "leaves": "leaf"}


def ingredient_key(name: str) -> str:
    """Normalize simple English plurals and preparation words without guessing substitutes."""
    if name.casefold().strip() == "cooking oil":
        return "oil"
    words = re.findall(r"[a-z]+", name.casefold())
    normalized = []
    for word in words:
        if word in INGREDIENT_DESCRIPTORS:
            continue
        word = IRREGULAR_INGREDIENT_PLURALS.get(word, word)
        if word.endswith("s") and not word.endswith(("ss", "us")) and len(word) > 3:
            word = word[:-1]
        normalized.append(word)
    return " ".join(normalized)


PANTRY_STAPLES = {
    "water", "oil", "vegetable oil", "olive oil", "canola oil", "sunflower oil",
    "sesame oil", "chili oil", "peanut oil",
    "salt", "pepper", "black pepper", "white pepper", "sugar", "brown sugar",
    "vinegar", "rice vinegar", "white vinegar", "soy sauce", "paprika",
    "cumin", "chili flake", "red pepper flake", "dried oregano", "dried basil",
    "chili powder", "chilli powder", "cayenne", "cayenne pepper", "turmeric", "ground turmeric",
    "ground cumin", "ground coriander", "coriander powder", "garam masala", "curry powder",
    "dried thyme", "dried rosemary", "cinnamon", "ground cinnamon", "nutmeg",
    "garlic powder", "onion powder", "ground ginger", "cornstarch", "cornflour",
    "garlic", "ginger",
}
