# T3 — Candidate retrieval for chemprop

Repository [chemprop/chemprop](https://github.com/chemprop/chemprop) at `673a87cacc735ebf083e940f389aab0403b182a2` (2026-04-07), outgoing library `lightning` 2.6.1.

## Run

- Code: `candidate_retrieval.main` on branch `recon-pipeline` at `426dd47ba287d35cbdd52c4206278f95fd3b00e9`, CodeQL 2.27 on the host.
- Command: `python -m candidate_retrieval.main pypi <checkout> lightning 2.6.1 --mode record --snapshot-id t3-chemprop --data-dir data/priors`.
- Model for API mapping: `deepseek/deepseek-v4-flash` through OpenRouter (default provider routing), 51 calls, run from 2026-10-14T10:28Z to 2026-10-14T11:14Z, errors: 0.
- Recorded lookups, run manifest and log: `data/candidate_retrieval/t3/` in the main checkout (git-ignored, 1.4 GB). Result JSON: `candidates_chemprop.json` next to this file.
- CodeQL rows for `lightning`: 870. Candidates generated before the gate: 49 (OSV for the version upgrade, Libraries.io keyword ranks for substitutes; the co-migration prior has no `lightning` pairs, so `prior_support` is 0 everywhere).

## Lightning members the repo uses (15, the coverage denominator)

`__version__`, `pytorch`, `pytorch.LightningModule`, `pytorch.Trainer`, `pytorch.__version__`, `pytorch.callbacks.EarlyStopping`, `pytorch.callbacks.ModelCheckpoint`, `pytorch.callbacks.progress.tqdm_progress.TQDMProgressBar`, `pytorch.callbacks.progress.tqdm_progress.Tqdm`, `pytorch.core.mixins.HyperparametersMixin`, `pytorch.loggers.CSVLogger`, `pytorch.loggers.TensorBoardLogger`, `pytorch.seed_everything`, `pytorch.strategies.DDPStrategy`, `pytorch.utilities.parsing.AttributeDict`

## Candidates that passed the gate (ranked, lower security score is safer)

| Rank | Candidate | Kind | Relation | API coverage | Security score | added_dependencies | Scorecard maintained / code_review / security_policy | Warnings | What it is |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `lightning` 2.6.6 | version | VERSION_UPGRADE | 0.87 | 1.75 | 0 | 10.0 / 10.0 / 6.0 | 0 | Same library, patched release. Fixes CVE-2026-58659, but the project stays on Lightning. |
| 2 | `keras` 3.15.1 | substitution | COMPETITOR | 0.80 | 3.75 | 9 | 10.0 / 8.0 / 10.0 | 0 | Keras 3 with its PyTorch backend: a different training framework. The LLM's mapping is loose (`LightningModule` -> `keras.layers.TorchModuleWrapper`), so the real coverage is lower than the number says. |
| 3 | `pytorch-lightning` 2.6.6 | substitution | COMPETITOR | 0.53 | 1.75 | 0 | 10.0 / 10.0 / 6.0 | 0 | Same project and same code under its older PyPI name, which is the name the 2.6.2/2.6.3 malware was published under. Not a move off Lightning. |

API mappings the LLM chose for the substitutes:

- `keras`: `pytorch.LightningModule` -> `keras.layers.TorchModuleWrapper`; `pytorch.Trainer` -> `keras.src.trainers.trainer.Trainer`; `pytorch.__version__` -> `keras.__version__`; `pytorch.callbacks.EarlyStopping` -> `keras.callbacks.EarlyStopping`; `pytorch.callbacks.ModelCheckpoint` -> `keras.callbacks.ModelCheckpoint`; `pytorch.callbacks.progress.tqdm_progress.TQDMProgressBar` -> `keras.callbacks.ProgbarLogger`; `pytorch.callbacks.progress.tqdm_progress.Tqdm` -> `keras.utils.Progbar`; `pytorch.loggers.CSVLogger` -> `keras.callbacks.CSVLogger`; `pytorch.loggers.TensorBoardLogger` -> `keras.callbacks.TensorBoard`; `pytorch.seed_everything` -> `keras.utils.set_random_seed`; `pytorch.strategies.DDPStrategy` -> `keras.distribution.DataParallel`
- `pytorch-lightning`: `pytorch.LightningModule` -> `pytorch_lightning.LightningModule`; `pytorch.Trainer` -> `pytorch_lightning.Trainer`; `pytorch.callbacks.EarlyStopping` -> `pytorch_lightning.callbacks.EarlyStopping`; `pytorch.loggers.TensorBoardLogger` -> `pytorch_lightning.loggers.TensorBoardLogger`; `pytorch.seed_everything` -> `pytorch_lightning.seed_everything`; `pytorch.strategies.DDPStrategy` -> `pytorch_lightning.strategies.DDPStrategy`; `pytorch.utilities.parsing.AttributeDict` -> `pytorch_lightning.utilities.AttributeDict`

The version candidate covers less than 1.00 although 2.6.1 -> 2.6.6 is a patch line. That is most likely the static API-surface extraction missing re-exported members, not removed APIs; not checked.

## Candidates the gate dropped (46)

Every drop has the same reason: too few of the members above have a counterpart. The gate's threshold is 0.20.

| Candidate | Reason |
|---|---|
| `sentence-transformers` | API coverage 0.00 below 0.20 |
| `accelerate` | API coverage 0.07 below 0.20 |
| `diffusers` | API coverage 0.07 below 0.20 |
| `peft` | API coverage 0.00 below 0.20 |
| `albumentations` | API coverage 0.13 below 0.20 |
| `mne` | API coverage 0.00 below 0.20 |
| `tokenizers` | API coverage 0.07 below 0.20 |
| `einops` | API coverage 0.00 below 0.20 |
| `torch` | API coverage 0.07 below 0.20 |
| `datasets` | API coverage 0.07 below 0.20 |
| `gradio` | API coverage 0.07 below 0.20 |
| `transformers` | API coverage 0.07 below 0.20 |
| `huggingface-hub` | API coverage 0.00 below 0.20 |
| `ultralytics` | API coverage 0.13 below 0.20 |
| `ray` | API coverage 0.13 below 0.20 |
| `onnx` | API coverage 0.00 below 0.20 |
| `deepspeed` | API coverage 0.07 below 0.20 |
| `gymnasium` | API coverage 0.00 below 0.20 |
| `torchmetrics` | API coverage 0.00 below 0.20 |
| `pettingzoo` | API coverage 0.00 below 0.20 |
| `supervision` | API coverage 0.00 below 0.20 |
| `livekit-agents` | API coverage 0.00 below 0.20 |
| `captum` | API coverage 0.00 below 0.20 |
| `dm-control` | API coverage 0.00 below 0.20 |
| `spacy` | API coverage 0.07 below 0.20 |
| `marimo` | API coverage 0.07 below 0.20 |
| `sktime` | API coverage 0.00 below 0.20 |
| `x-transformers` | API coverage 0.00 below 0.20 |
| `vector-quantize-pytorch` | API coverage 0.00 below 0.20 |
| `elevenlabs` | API coverage 0.07 below 0.20 |
| `pandas` | API coverage 0.00 below 0.20 |
| `matplotlib` | API coverage 0.07 below 0.20 |
| `scikit-learn` | API coverage 0.07 below 0.20 |
| `streamlit` | API coverage 0.07 below 0.20 |
| `ipython` | API coverage 0.07 below 0.20 |
| `statsmodels` | API coverage 0.07 below 0.20 |
| `torchvision` | API coverage 0.07 below 0.20 |
| `nltk` | API coverage 0.07 below 0.20 |
| `requests` | API coverage 0.00 below 0.20 |
| `numpy` | API coverage 0.07 below 0.20 |
| `ruff` | API coverage 0.00 below 0.20 |
| `pytest` | API coverage 0.07 below 0.20 |
| `black` | API coverage 0.00 below 0.20 |
| `pydantic` | API coverage 0.07 below 0.20 |
| `click` | API coverage 0.00 below 0.20 |
| `django` | API coverage 0.07 below 0.20 |

## Pick

Pending: the user picks the target library.
