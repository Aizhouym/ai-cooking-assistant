"""Download the pinned FLUX.2 Klein components used by the local image worker."""
import os
from pathlib import Path

from huggingface_hub import snapshot_download

if __name__ == '__main__':
    snapshot_download(
        'black-forest-labs/FLUX.2-klein-4B', revision='e7b7dc27f91deacad38e78976d1f2b499d76a294',
        local_dir=os.getenv('COOK_IMAGE_MODEL_DIR', str(Path.home() / '.cache/cook-tonight/flux2-klein-4b')),
        allow_patterns=['model_index.json','scheduler/*','tokenizer/*',
                        'text_encoder/*','transformer/*','vae/*','LICENSE*','README.md'],
        max_workers=4,
    )
