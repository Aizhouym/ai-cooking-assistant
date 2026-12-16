from io import BytesIO
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app.catalog import catalog_recipes, scaled_amount
from app.main import Recipe, RecommendRequest, app, catalog_matches, complete_common_ingredients, remove_unlisted_tip_ingredients, parse_model_json

client = TestClient(app)


@pytest.fixture(autouse=True)
def isolate_model_recipe_tests_from_catalog():
    with patch("app.main.catalog_matches", return_value=[]):
        yield


def test_text_pantry_can_be_confirmed_without_model():
    response = client.post("/api/analyze", data={"mode": "pantry", "text": "tomatoes, eggs; tomatoes\nonions"})
    assert response.status_code == 200
    assert response.json()["visible_ingredients"] == ["tomatoes", "eggs", "onions"]


def test_model_json_accepts_fenced_output_and_discards_thinking():
    assert parse_model_json('<think>internal</think>\n```json\n{"recipes": []}\n```') == {"recipes": []}


def test_image_analysis_keeps_visible_and_uncertain_items_separate():
    photo = BytesIO()
    Image.new("RGB", (32, 32), "red").save(photo, format="PNG")
    generated = {"dish_candidates": [], "visible_ingredients": ["tomatoes"], "uncertain_items": ["red sauce"]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/analyze", data={"mode": "pantry", "text": "eggs"},
                               files={"image": ("pantry.png", photo.getvalue(), "image/png")})
    assert response.status_code == 200
    assert response.json()["visible_ingredients"] == ["tomatoes", "eggs"]
    assert response.json()["uncertain_items"] == ["red sauce"]


def test_seasoning_used_in_steps_is_added_to_shopping_list():
    recipe = Recipe(title="Tomato and egg stir-fry", description="Quick dinner", minutes=15, servings=2,
                    ingredients=[{"name": "tomatoes", "amount": "2"}, {"name": "eggs", "amount": "2"}],
                    steps=["Beat the eggs.", "Add a little oil and fry the eggs."])
    complete_common_ingredients(recipe)
    assert any(item.name == "cooking oil" for item in recipe.ingredients)


def test_stir_fry_lists_oil_even_when_model_omits_it():
    recipe = Recipe(title="Tomato and egg stir-fry", description="Quick dinner", minutes=15, servings=2,
                    ingredients=[{"name": "tomatoes", "amount": "2"}, {"name": "eggs", "amount": "2"}],
                    steps=["Beat the eggs.", "Stir-fry the eggs and tomatoes."])
    complete_common_ingredients(recipe)
    assert any(item.name == "cooking oil" for item in recipe.ingredients)


def test_recipe_filter_blocks_declared_peanut_allergy():
    generated = {"recipes": [
        {"title": "Peanut noodles", "description": "Rich peanut flavor", "minutes": 15, "servings": 2,
         "ingredients": [{"name": "noodles", "amount": "200 g"}, {"name": "peanut sauce", "amount": "2 tbsp"}],
         "steps": ["Boil the noodles.", "Toss with peanut sauce."]},
        {"title": "Tomato and egg skillet", "description": "Quick dinner", "minutes": 15, "servings": 2,
         "ingredients": [{"name": "tomatoes", "amount": "2"}, {"name": "eggs", "amount": "2"}],
         "steps": ["Slice the tomatoes and beat the eggs.", "Cook in a dry nonstick pan and serve."]},
    ]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={
            "mode": "pantry", "ingredients": ["tomatoes", "eggs"],
            "preferences": {"allergies": ["peanuts"], "max_minutes": 30},
        })
    assert response.status_code == 200
    assert [recipe["title"] for recipe in response.json()["recipes"]] == ["Tomato and egg skillet"]


def test_empty_safe_result_is_not_shown_as_safe():
    generated = {"recipes": [{"title": "Cheese omelet", "description": "Breakfast", "minutes": 15, "servings": 2,
                              "ingredients": [{"name": "cheese", "amount": "30 g"}, {"name": "eggs", "amount": "2"}],
                              "steps": ["Beat the eggs.", "Cook in a pan."]}]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["eggs"],
                                                       "preferences": {"allergies": ["milk"]}})
    assert response.status_code == 422


def test_pantry_recipe_uses_only_confirmed_ingredients():
    generated = {"recipes": [{"title": "Tomato and egg skillet", "description": "A simple dinner", "minutes": 15,
                              "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                             {"name": "eggs", "amount": "2"}],
                              "steps": ["Slice the tomatoes and beat the eggs.",
                                        "Cook both in a dry nonstick pan until the eggs set."]}]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomato", "egg"]})
    assert response.status_code == 200
    recipe = response.json()["recipes"][0]
    assert recipe["available"] == ["tomatoes", "eggs"]
    assert recipe["to_prepare"] == []


def test_extra_vegetable_is_shown_as_shopping_item():
    generated = {"recipes": [{"title": "Tomato and egg with carrots", "description": "Quick dinner", "minutes": 15,
                              "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                             {"name": "eggs", "amount": "2"},
                                                             {"name": "carrots", "amount": "1"}],
                              "steps": ["Slice the tomatoes and carrots.", "Cook with the eggs."]}]}
    model = AsyncMock(return_value=generated)
    with patch("app.main.model_json", new=model):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 200
    recipe = response.json()["recipes"][0]
    assert recipe["available"] == ["tomatoes", "eggs"]
    assert recipe["to_prepare"] == ["carrots"]
    assert recipe["assumed_staples"] == []
    assert model.await_count == 2


def test_unlisted_seasoning_in_steps_is_shown_as_pantry_basic():
    generated = {"recipes": [{"title": "Tomato and egg skillet", "description": "Quick dinner", "minutes": 15,
                              "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                             {"name": "eggs", "amount": "2"}],
                              "steps": ["Slice the tomatoes.", "Cook the eggs and season with salt."]}]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 200
    recipe = response.json()["recipes"][0]
    assert recipe["assumed_staples"] == ["salt"]
    assert recipe["to_prepare"] == []


def test_unlisted_vegetable_in_steps_is_rejected():
    generated = {"recipes": [{"title": "Tomato and egg skillet", "description": "Quick dinner", "minutes": 15,
                              "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                             {"name": "eggs", "amount": "2"}],
                              "steps": ["Slice the tomatoes and carrots.", "Cook with the eggs."]}]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 422


def test_optional_tip_cannot_hide_an_extra_ingredient():
    recipe = Recipe(title="Tomato egg soup", description="Light soup", minutes=15, servings=2,
                    ingredients=[{"name": "tomatoes", "amount": "2"}, {"name": "eggs", "amount": "2"}],
                    steps=["Slice the tomatoes.", "Cook with the eggs."],
                    tips="Serve with rice if you have some.")
    remove_unlisted_tip_ingredients(recipe)
    assert recipe.tips == ""


def test_vague_extra_vegetables_in_steps_are_rejected():
    generated = {"recipes": [{"title": "Tomato and egg skillet", "description": "Quick dinner", "minutes": 15,
                              "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                             {"name": "eggs", "amount": "2"}],
                              "steps": ["Beat the eggs.", "Add the tomatoes and vegetables to the pan."]}]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 422


def test_insufficient_ingredients_returns_guidance():
    with patch("app.main.model_json", new=AsyncMock(return_value={"recipes": []})):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes"]})
    assert response.status_code == 422
    assert "Add another main ingredient" in response.json()["detail"]


def test_recipe_with_available_main_ingredients_is_prioritized():
    extra = {"recipes": [{"title": "Tomato egg carrot skillet", "description": "A simple skillet", "minutes": 15,
                          "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                           {"name": "eggs", "amount": "2"},
                                                           {"name": "carrots", "amount": "1"}],
                          "steps": ["Slice the tomatoes and carrots.", "Cook them with the eggs."]}]}
    ready = {"recipes": [{"title": "Tomato egg stir-fry", "description": "A quick skillet", "minutes": 15,
                          "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                           {"name": "eggs", "amount": "2"}],
                          "steps": ["Slice the tomatoes and beat the eggs.", "Stir-fry until cooked."]}]}
    model = AsyncMock(side_effect=[extra, ready])
    with patch("app.main.model_json", new=model):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 200
    assert [recipe["title"] for recipe in response.json()["recipes"]] == [
        "Tomato egg stir-fry", "Tomato egg carrot skillet"]
    assert response.json()["recipes"][0]["assumed_staples"] == ["cooking oil"]


def test_empty_first_attempt_can_recover_with_a_simple_recipe():
    generated = {"recipes": [{"title": "Tomato and egg skillet", "description": "A simple dinner", "minutes": 15,
                              "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                             {"name": "eggs", "amount": "2"}],
                              "steps": ["Slice the tomatoes and beat the eggs.",
                                        "Cook in a dry nonstick pan until the eggs set."]}]}
    model = AsyncMock(side_effect=[{"recipes": []}, generated])
    with patch("app.main.model_json", new=model):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 200
    assert model.await_count == 2


def test_unitools_snapshot_has_recipes_and_photos():
    recipes = catalog_recipes()
    assert len(recipes) == 501
    assert sum(bool(recipe.get("photo")) for recipe in recipes) == 406
    menemen = next(recipe for recipe in recipes if recipe["slug"] == "menemen")
    eggs = next(item for item in menemen["ingredients"] if item["id"] == "eggs")
    assert scaled_amount(eggs, 2, menemen["baseServings"]) == "4"


def test_unitools_recipe_scales_servings_calories_and_discloses_missing_food():
    with patch("app.main.catalog_matches", wraps=catalog_matches), \
         patch("app.main.model_json", new=AsyncMock(return_value={"recipes": []})):
        response = client.post("/api/recommend", json={
            "mode": "dish", "dish_name": "Menemen", "ingredients": ["tomatoes", "eggs"],
            "preferences": {"servings": 2, "max_minutes": 45},
        })
    assert response.status_code == 200
    recipe = response.json()["recipes"][0]
    assert recipe["source_name"] == "UniTools"
    assert recipe["calories_per_serving"] == 310
    assert recipe["calories_total"] == 620
    assert recipe["photo_url"].endswith("/menemen.jpg")
    assert recipe["photo_author"] and recipe["photo_license"]
    assert recipe["cuisine"] == "Turkish"
    assert recipe["available"] == ["Ripe tomatoes", "Eggs"]
    assert recipe["to_prepare"] == ["Long green peppers", "Butter", "White cheese"]


def test_unitools_dish_obeys_allergy_filter():
    request = RecommendRequest(mode="dish", dish_name="Menemen", ingredients=["tomatoes", "eggs"],
                               preferences={"allergies": ["eggs"]})
    assert catalog_matches(request, {"tomato", "egg"}) == []


def test_dish_mode_can_show_a_catalog_recipe_and_a_qwen_version():
    generated = {"recipes": [{"title": "Quick Menemen", "description": "A simplified Turkish tomato egg dish",
                              "cuisine": "Turkish", "minutes": 15, "servings": 2,
                              "ingredients": [{"name": "tomatoes", "amount": "2"}, {"name": "eggs", "amount": "2"}],
                              "steps": ["Slice the tomatoes and beat the eggs.",
                                        "Cook the tomatoes, then add the eggs in a dry nonstick pan."]}]}
    with patch("app.main.catalog_matches", wraps=catalog_matches), \
         patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={"mode": "dish", "dish_name": "Menemen",
                                                       "ingredients": ["tomatoes", "eggs"],
                                                       "preferences": {"cuisine": "Turkish"}})
    assert response.status_code == 200
    recipes = response.json()["recipes"]
    assert [recipe["title"] for recipe in recipes] == ["Quick Menemen", "Menemen"]
    assert [recipe["source_name"] for recipe in recipes] == ["Cook Tonight AI", "UniTools"]


def test_unitools_dish_respects_recognized_cuisine_preference():
    request = RecommendRequest(mode="pantry", ingredients=["tomatoes", "eggs"],
                               preferences={"cuisine": "Italian"})
    assert all(recipe.title != "Menemen" for recipe in catalog_matches(request, {"tomato", "egg"}))


def test_unknown_cuisine_does_not_leak_unrelated_catalog_recipes():
    request = RecommendRequest(mode="pantry", ingredients=["tomatoes", "eggs"],
                               preferences={"cuisine": "Southern US"})
    assert catalog_matches(request, {"tomato", "egg"}) == []


def test_catalog_can_suggest_a_dish_with_one_available_main_ingredient_if_others_are_disclosed():
    request = RecommendRequest(mode="pantry", ingredients=["tomatoes", "eggs"])
    matches = catalog_matches(request, {"tomato", "egg"})
    carbonara = next(recipe for recipe in matches if recipe.title == "Spaghetti carbonara")
    assert carbonara.available == ["Egg yolks", "Whole egg"]
    assert "Spaghetti" in carbonara.to_prepare


def test_catalog_matches_still_leave_room_for_qwen_ideas():
    catalog = [Recipe(title=f"Library recipe {index}", description="From the library", cuisine=["Turkish", "Italian", "Chinese"][index],
                      minutes=20, servings=2, ingredients=[{"name": "tomatoes", "amount": "2"}],
                      steps=["Slice the tomatoes.", "Cook the tomatoes."], available=["tomatoes"],
                      calories_per_serving=100, calories_total=200, source_name="UniTools") for index in range(3)]
    generated = {"recipes": [{"title": "Tomato egg skillet", "description": "A quick meal", "cuisine": "Chinese",
                              "minutes": 15, "servings": 2,
                              "ingredients": [{"name": "tomatoes", "amount": "2"}, {"name": "eggs", "amount": "2"}],
                              "steps": ["Slice the tomatoes and beat the eggs.", "Cook both in a dry nonstick pan."]}]}
    model = AsyncMock(return_value=generated)
    with patch("app.main.catalog_matches", return_value=catalog), patch("app.main.model_json", new=model):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 200
    assert model.await_count >= 1
    recipes = response.json()["recipes"]
    assert [recipe["source_name"] for recipe in recipes[:3]] == ["UniTools", "UniTools", "Cook Tonight AI"]
    assert recipes[2]["cuisine"] == "Chinese"


def test_selected_cuisine_rejects_qwen_recipe_from_another_tradition():
    generated = {"recipes": [{"title": "Italian tomato eggs", "description": "A quick meal", "cuisine": "Italian",
                              "minutes": 15, "servings": 2,
                              "ingredients": [{"name": "tomatoes", "amount": "2"}, {"name": "eggs", "amount": "2"}],
                              "steps": ["Slice the tomatoes and beat the eggs.", "Cook both in a dry nonstick pan."]}]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"],
                                                       "preferences": {"cuisine": "Chinese"}})
    assert response.status_code == 422


def test_generated_recipe_calorie_components_are_summed_for_whole_dish():
    generated = {"recipes": [{"title": "Tomato egg skillet", "description": "Quick dinner", "minutes": 15,
                              "servings": 2, "ingredients": [{"name": "tomatoes", "amount": "2"},
                                                               {"name": "eggs", "amount": "2"},
                                                               {"name": "cooking oil", "amount": "1 tbsp"}],
                              "steps": ["Slice the tomatoes and beat the eggs.", "Fry in cooking oil."],
                              "calorie_components": [{"name": "tomatoes", "kcal": 44},
                                                     {"name": "eggs", "kcal": 144},
                                                     {"name": "cooking oil", "kcal": 120}]}]}
    with patch("app.main.model_json", new=AsyncMock(return_value=generated)):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 200
    recipe = response.json()["recipes"][0]
    assert recipe["calories_total"] == 308
    assert recipe["calories_per_serving"] == 154
    assert sum(item["kcal"] for item in recipe["calorie_components"]) == 308


def test_catalog_recipe_remains_available_when_qwen_is_offline():
    with patch("app.main.catalog_matches", wraps=catalog_matches), \
         patch("app.main.model_json", new=AsyncMock(side_effect=HTTPException(503, "Model offline"))):
        response = client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["tomatoes", "eggs"]})
    assert response.status_code == 200
    assert response.json()["recipes"][0]["title"] == "Menemen"
    assert response.json()["recipes"][0]["calories_total"] == 620
