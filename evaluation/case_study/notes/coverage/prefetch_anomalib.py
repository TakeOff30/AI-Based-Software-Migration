"""Downloads the pretrained weights and auxiliary datasets anomalib's model tests need, so the
offline passes can run them. Builds each model the way tests/integration/model/test_models.py
does and triggers the downloads that anomalib defers to training setup.

Run with network, from the anomalib checkout, with the same XDG_CACHE_HOME as the offline passes.
"""
import gc

from anomalib.models import get_model, list_models

SKIPPED_BY_TESTS = {"ai_vad", "fuvas"}
EFFICIENT_AD_IMAGE_SIZE = (256, 256)

for name in sorted(list_models() - SKIPPED_BY_TESTS):
    print(f"prefetch: {name}", flush=True)
    model = get_model(name)
    if name == "efficient_ad":
        model.prepare_pretrained_model()
        model.prepare_imagenette_data(EFFICIENT_AD_IMAGE_SIZE)
    elif name == "dsr":
        model.prepare_pretrained_model()
    del model
    gc.collect()
