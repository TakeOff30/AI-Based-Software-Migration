# T3 — Candidate retrieval for anomalib

Repository [open-edge-platform/anomalib](https://github.com/open-edge-platform/anomalib) at `f19431f1ae54a1ac9624c916898251fc8044c39d` (2026-05-01), outgoing library `lightning` 2.6.1.

## Run

- Code: `candidate_retrieval.main` on branch `recon-pipeline` at `426dd47ba287d35cbdd52c4206278f95fd3b00e9`, CodeQL 2.27 on the host.
- Command: `python -m candidate_retrieval.main pypi <checkout> lightning 2.6.1 --mode record --snapshot-id t3-anomalib --data-dir data/priors`.
- Model for API mapping: `deepseek/deepseek-v4-flash` through OpenRouter (default provider routing), 58 calls, run from 2026-10-14T11:15Z to 2026-10-14T12:15Z, errors: 0.
- Recorded lookups, run manifest and log: `data/candidate_retrieval/t3/` in the main checkout (git-ignored, 1.4 GB). Result JSON: `candidates_anomalib.json` next to this file.
- CodeQL rows for `lightning`: 2772 (this macOS run also counts files twice under capitalised paths, see `repo_search.md`; coverage is measured on member names, so it is not affected). Candidates generated before the gate: 49 (OSV for the version upgrade, Libraries.io keyword ranks for substitutes; the co-migration prior has no `lightning` pairs, so `prior_support` is 0 everywhere).

## Lightning members the repo uses (44, the coverage denominator)

`Callback`, `LightningModule`, `Trainer`, `fabric.utilities.types._PATH`, `pytorch`, `pytorch.Callback`, `pytorch.LightningModule`, `pytorch.Trainer`, `pytorch.accelerators.Accelerator`, `pytorch.accelerators.AcceleratorRegistry`, `pytorch.accelerators.AcceleratorRegistry.register`, `pytorch.callbacks.Callback`, `pytorch.callbacks.EarlyStopping`, `pytorch.callbacks.ModelCheckpoint`, `pytorch.callbacks.RichProgressBar`, `pytorch.callbacks.progress.rich_progress.RichProgressBar`, `pytorch.cli.LRSchedulerTypeTuple`, `pytorch.cli.LightningArgumentParser`, `pytorch.cli.LightningCLI`, `pytorch.cli.LightningCLI.configure_optimizers`, `pytorch.cli.SaveConfigCallback`, `pytorch.cli.instantiate_class`, `pytorch.core.datamodule.LightningDataModule`, `pytorch.core.optimizer.LightningOptimizer`, `pytorch.loggers.Logger`, `pytorch.loggers.comet.CometLogger`, `pytorch.loggers.mlflow.MLFlowLogger`, `pytorch.loggers.tensorboard.TensorBoardLogger`, `pytorch.loggers.wandb.WandbLogger`, `pytorch.strategies.SingleDeviceStrategy`, `pytorch.strategies.StrategyRegistry`, `pytorch.strategies.StrategyRegistry.register`, `pytorch.trainer.Trainer`, `pytorch.trainer.states.TrainerFn`, `pytorch.trainer.states.TrainerFn.FITTING`, `pytorch.trainer.states.TrainerFn.VALIDATING`, `pytorch.utilities.exceptions.MisconfigurationException`, `pytorch.utilities.rank_zero_only`, `pytorch.utilities.types.EVAL_DATALOADERS`, `pytorch.utilities.types.OptimizerLRScheduler`, `pytorch.utilities.types.STEP_OUTPUT`, `pytorch.utilities.types.TRAIN_DATALOADERS`, `pytorch.utilities.types._EVALUATE_OUTPUT`, `pytorch.utilities.types._PREDICT_OUTPUT`

## Candidates that passed the gate (ranked, lower security score is safer)

| Rank | Candidate | Kind | Relation | API coverage | Security score | added_dependencies | Scorecard maintained / code_review / security_policy | Warnings | What it is |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `lightning` 2.6.6 | version | VERSION_UPGRADE | 0.82 | 2.75 | 0 | 10.0 / 10.0 / 6.0 | 0 | Same library, patched release. Fixes CVE-2026-58659, but the project stays on Lightning. |
| 2 | `pytorch-lightning` 2.6.6 | substitution | COMPETITOR | 0.47 | 2.75 | 0 | 10.0 / 10.0 / 6.0 | 0 | Same project and same code under its older PyPI name, which is the name the 2.6.2/2.6.3 malware was published under. Not a move off Lightning. |

API mappings the LLM chose for the substitutes:

- `pytorch-lightning`: `pytorch.Callback` -> `pytorch_lightning.Callback`; `pytorch.LightningModule` -> `pytorch_lightning.LightningModule`; `pytorch.Trainer` -> `pytorch_lightning.Trainer`; `pytorch.accelerators.Accelerator` -> `pytorch_lightning.accelerators.Accelerator`; `pytorch.accelerators.AcceleratorRegistry.register` -> `pytorch_lightning.accelerators.Accelerator.register_accelerators`; `pytorch.callbacks.Callback` -> `pytorch_lightning.Callback`; `pytorch.callbacks.EarlyStopping` -> `pytorch_lightning.callbacks.EarlyStopping`; `pytorch.callbacks.ModelCheckpoint` -> `pytorch_lightning.callbacks.ModelCheckpoint`; `pytorch.callbacks.RichProgressBar` -> `pytorch_lightning.callbacks.RichProgressBar`; `pytorch.callbacks.progress.rich_progress.RichProgressBar` -> `pytorch_lightning.callbacks.RichProgressBar`; `pytorch.cli.LRSchedulerTypeTuple` -> `pytorch_lightning.cli.LRSchedulerTypeTuple`; `pytorch.cli.LightningArgumentParser` -> `pytorch_lightning.cli.LightningArgumentParser`; `pytorch.cli.LightningCLI` -> `pytorch_lightning.cli.LightningCLI`; `pytorch.utilities.types.OptimizerLRScheduler` -> `pytorch_lightning.utilities.types.OptimizerLRScheduler`; `pytorch.utilities.types.STEP_OUTPUT` -> `pytorch_lightning.utilities.types.STEP_OUTPUT`; `pytorch.utilities.types.TRAIN_DATALOADERS` -> `pytorch_lightning.utilities.types.TRAIN_DATALOADERS`

The version candidate covers less than 1.00 although 2.6.1 -> 2.6.6 is a patch line. That is most likely the static API-surface extraction missing re-exported members, not removed APIs; not checked.

## Candidates the gate dropped (47)

Every drop has the same reason: too few of the members above have a counterpart. The gate's threshold is 0.20.

| Candidate | Reason |
|---|---|
| `sentence-transformers` | API coverage 0.00 below 0.20 |
| `accelerate` | API coverage 0.00 below 0.20 |
| `diffusers` | API coverage 0.00 below 0.20 |
| `peft` | API coverage 0.00 below 0.20 |
| `albumentations` | API coverage 0.02 below 0.20 |
| `mne` | API coverage 0.00 below 0.20 |
| `tokenizers` | API coverage 0.02 below 0.20 |
| `einops` | API coverage 0.00 below 0.20 |
| `torch` | API coverage 0.00 below 0.20 |
| `datasets` | API coverage 0.00 below 0.20 |
| `gradio` | API coverage 0.00 below 0.20 |
| `transformers` | API coverage 0.02 below 0.20 |
| `huggingface-hub` | API coverage 0.00 below 0.20 |
| `keras` | API coverage 0.04 below 0.20 |
| `ultralytics` | API coverage 0.02 below 0.20 |
| `ray` | API coverage 0.04 below 0.20 |
| `onnx` | API coverage 0.00 below 0.20 |
| `deepspeed` | API coverage 0.00 below 0.20 |
| `gymnasium` | API coverage 0.00 below 0.20 |
| `torchmetrics` | API coverage 0.00 below 0.20 |
| `pettingzoo` | API coverage 0.00 below 0.20 |
| `supervision` | API coverage 0.00 below 0.20 |
| `livekit-agents` | API coverage 0.00 below 0.20 |
| `captum` | API coverage 0.00 below 0.20 |
| `dm-control` | API coverage 0.00 below 0.20 |
| `spacy` | API coverage 0.00 below 0.20 |
| `marimo` | API coverage 0.00 below 0.20 |
| `sktime` | API coverage 0.04 below 0.20 |
| `x-transformers` | API coverage 0.00 below 0.20 |
| `vector-quantize-pytorch` | API coverage 0.00 below 0.20 |
| `elevenlabs` | API coverage 0.02 below 0.20 |
| `pandas` | API coverage 0.00 below 0.20 |
| `matplotlib` | API coverage 0.00 below 0.20 |
| `scikit-learn` | API coverage 0.00 below 0.20 |
| `streamlit` | API coverage 0.00 below 0.20 |
| `ipython` | API coverage 0.00 below 0.20 |
| `statsmodels` | API coverage 0.00 below 0.20 |
| `torchvision` | API coverage 0.00 below 0.20 |
| `nltk` | API coverage 0.00 below 0.20 |
| `requests` | API coverage 0.00 below 0.20 |
| `numpy` | API coverage 0.00 below 0.20 |
| `ruff` | API coverage 0.00 below 0.20 |
| `pytest` | API coverage 0.00 below 0.20 |
| `black` | API coverage 0.00 below 0.20 |
| `pydantic` | API coverage 0.00 below 0.20 |
| `click` | API coverage 0.00 below 0.20 |
| `django` | API coverage 0.00 below 0.20 |

## Pick

Pending: the user picks the target library.
