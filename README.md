# Cook Tonight · AI Cooking Assistant

Turn a fridge photo, a dish name, or a list of ingredients into a cooking plan. Confirm what you have, choose a cuisine, and compare recipe cards with quantities, shopping needs, estimated calories, and step-by-step instructions.

![Cook Tonight home screen with ingredient entry and dish recreation](docs/home.png)

[See a finished cooking plan](docs/cooking-plan.png) · [Architecture](docs/ARCHITECTURE.md) · [GPU setup](docs/SETUP.md) · [Recipe credits](data/README.md)

## Try it without a GPU

Use Python 3.11–3.13 and Bash. Run these commands from the repository root.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
bash scripts/start_app.sh
```

Open [Cook Tonight](http://127.0.0.1:7860). The Qwen indicator will show that the model is offline. You can still find recipes in the included catalog.

1. Choose **Use what I have** and enter `spaghetti, eggs, pecorino, guanciale`.
2. Select **Analyze and continue**, then **Italian** and **Only what I have**.
3. Keep the stovetop and 45-minute limit. Select **Find recipes** to see **Spaghetti carbonara**.

The text catalog works offline. Catalog photos load from UniTools. Without Qwen, requests that lack a matching catalog or built-in recipe may fail. Follow the [model setup guide](docs/SETUP.md) to enable the full workflow.

## How the assistant works

| Component | Role |
| --- | --- |
| FastAPI and SQLite | Validate inputs, track generation jobs, and resume interrupted requests. |
| UniTools World Recipes | Search 501 recipes by ingredient, cuisine, time, and equipment. |
| Qwen3.8-27B-FP8 via vLLM | Recognize visible ingredients, propose original recipes, and review generated illustrations. |
| Python recipe checks | Compare ingredients, steps, and preferences. Send specific correction requests to Qwen when a candidate fails. |
| FLUX.2 Klein 4B | Generate a serving illustration from the finalized recipe while the user reads the instructions. |
| HTML, CSS, and JavaScript | Present recipe cards, favorites, a shopping list, and cooking mode with a timer. No frontend build step is required. |

For example, **Only what I have** sets the extra main ingredient limit to zero. Basic oil and seasonings appear under **Pantry · check**. If you allow extra ingredients, the card lists their quantities under **To buy**. The app cannot tell how much of each ingredient is in your kitchen.

Generated illustrations can differ from the actual dish. Calories are estimates. Review the ingredients and package labels yourself, especially for allergies.

## Tests

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Browser tests use Node.js 22 and Playwright. Run the last command with the app running in a separate terminal. Set `CHROME_PATH` to use an existing Chrome executable in place of the Playwright browser download.

```bash
npm ci
npx playwright install chromium
npm test
npm run test:app
```

These tests use controlled model responses. With all three services running, use `.venv/bin/python scripts/check_final_live.py` to exercise real generation. The [saved frittata example](evaluations/frittata-example.json) records one earlier image-generation run. It does not measure overall model accuracy.

## Data and privacy

The [UniTools snapshot](data/README.md) is credited to **UniTools — theunitools.com** under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Individual catalog photos have separate credits. The app displays these on the recipe cards. Model weights are downloaded separately.

Photos are processed by the configured model server. Confirmed inputs and recipes can remain in the local task database and browser storage. Keep `.runtime/`, `.tools/`, credentials, and model weights out of version control. The repository contains source code and example data. Running the web app requires a Python server.
