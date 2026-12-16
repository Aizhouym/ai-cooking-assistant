# How a recipe becomes a cooking plan

```mermaid
flowchart TD
    Input[Photo, dish name or ingredient list] --> Analyze[Recognize or clarify ingredients]
    Analyze --> Confirm[User confirms inventory and preferences]
    Confirm --> Jobs[FastAPI and SQLite job queue]
    Jobs --> Catalog[Search the UniTools catalog]
    Jobs --> Generate[Generate structured recipes with Qwen]
    Generate --> Check[Check ingredients, steps and preferences]
    Check -->|One corrective retry| Generate
    Check -->|Valid recipes| Merge[Filter and remove similar recipes]
    Catalog --> Merge
    Merge --> Plan[Recipe cards, shopping list and calorie estimates]
    Plan -->|Custom recipe| Render[Render a FLUX illustration]
    Render --> Display[Display the first available image]
    Display --> Review[Review with Qwen and refine in the background]
```

## Recognition and confirmation

The browser submits a photo or text to `POST /api/analyze`. Qwen identifies visible ingredients in photos. Text input can skip model inference. A broad entry such as “some meat” prompts a question before recommendation. The user chooses the cuisine directly and can edit the list, equipment, shopping limit, diet, and servings.

## Recommendation and validation

[The recommendation handler](../app/main.py) searches the pinned catalog using normalized ingredient names and title similarity. Qwen receives the user's confirmed inputs and independently generates a structured recipe. The model does not receive catalog recipes in its prompt. This application uses existing model weights without training or fine-tuning.

[Recipe checks](../app/recipe_quality.py) flag issues such as repeated instructions, cooking a prepared egg again, or adding hot seasoning to a mild dish. The handler also checks for unlisted ingredients and incompatible equipment. When needed it sends specific feedback for one more generation attempt. A small built-in American egg bake covers compatible oven requests when no other candidate qualifies. If the constraints cannot be met, the API explains the issue.

The server classifies each ingredient as available, a pantry item to check, or a purchase. For generated recipes it sums the estimated calories for the listed quantities and divides by servings. Catalog recipes use the source's per-serving estimate. Neither method measures the finished meal.

## Tasks and illustrations

The browser creates jobs with `POST /api/tasks` and polls or cancels them with `GET` or `DELETE /api/tasks/{id}`. The [job store](../app/jobs.py) uses a hashed browser identifier and an idempotency key to recover requests. Run one Uvicorn worker per SQLite database. The app and password gateway have separate databases. Task retention is seven days. Browser history and favorites are local to the browser and site origin.

[Image specifications](../app/recipe_images.py) bind each illustration to a recipe's title, ingredients, quantities, steps, servings, cuisine, method and appearance. The [worker](../app/image_worker.py) publishes the first render immediately. Qwen can review up to three candidates. The best available illustration stays visible during review and after later failures. A file hash ties the published image to its cache record. Catalog photos retain their own credits.

## Verification scope

[Tests](../tests/) cover API validation, image recovery, recipe checks, and the demo gateway. [Fixed example inputs](../evaluations/cases.json) support repeatable requests. Run `.venv/bin/python scripts/check_live.py` against a running deployment to exercise the recipe API, or use `.venv/bin/python scripts/evaluate.py --compare` against Qwen for a raw prompt comparison. The latter skips catalog matching and retries. The checks do not establish independent recognition accuracy, measured nutrition, or cooking feasibility.
