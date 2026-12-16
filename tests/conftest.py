import pytest
from app import recipe_images

@pytest.fixture(autouse=True)
def isolate_image_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(recipe_images, 'CACHE', tmp_path / 'recipe-images')
    # Unit tests exercise image contracts without creating real GPU jobs.
    monkeypatch.setenv('COOK_AUTO_IMAGES','0')
