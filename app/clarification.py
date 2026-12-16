"""Category-specific clarification, before ambiguous words become pantry inventory."""
import re

CATEGORIES = {
 'vegetables': {'question': 'Which vegetables do you have?', 'options': ['tomatoes','carrots','broccoli','spinach','onions','potatoes'], 'pattern': r'\b(?:vegetables?|veggies|greens|produce)\b'},
 'meat': {'question': 'What kind of meat do you have?', 'options': ['chicken','beef','pork','lamb','turkey','duck'], 'pattern': r'\bmeats?\b'},
 'seafood': {'question': 'Which fish or seafood do you have?', 'options': ['salmon','cod','tuna','shrimp','mussels'], 'pattern': r'\b(?:fish|seafood)\b'},
 'protein': {'question': 'Which protein ingredients do you have?', 'options': ['chicken','eggs','tofu','beans','lentils'], 'pattern': r'\bproteins?\b'},
 'fruit': {'question': 'Which fruit do you have?', 'options': ['apples','bananas','oranges','berries','lemons'], 'pattern': r'\bfruits?\b'},
 'grain': {'question': 'Which grains or starches do you have?', 'options': ['rice','pasta','bread','oats','potatoes'], 'pattern': r'\b(?:grains?|starches|carbs?)\b'},
 'dairy': {'question': 'Which dairy ingredients do you have?', 'options': ['milk','yogurt','cheddar cheese','butter'], 'pattern': r'\bdairy\b'},
 'herbs': {'question': 'Which herbs or seasonings do you have?', 'options': ['parsley','cilantro','basil','cumin','paprika'], 'pattern': r'\b(?:herbs?|seasonings?)\b'},
}
VAGUE = re.compile(r'^(?:(?:some|a few|mixed|assorted|various|fresh|frozen|leftover|other)\s+)*(?:vegetables?|veggies|greens|produce|fruits?|meats?|proteins?|fish|seafood|dairy|grains?|starches|carbs?|food|ingredients?|stuff|things|herbs?|seasonings)(?:\s+.*)?$', re.I)


def ambiguous_items(items):
    return [item for item in items if VAGUE.fullmatch(item.strip()) or item.strip() in {'一些蔬菜','蔬菜','一些食材','食材','肉','青菜'}]


def questions_for(items):
    result=[]
    for item in items:
        category = next((name for name, info in CATEGORIES.items() if re.search(info['pattern'], item, re.I)), 'ingredients')
        info=CATEGORIES.get(category, {'question':'Which specific ingredients do you have?', 'options':['tomatoes','eggs','chicken','rice','tofu']})
        result.append({'input':item,'category':category,'question':info['question'],'options':info['options']})
    return result
