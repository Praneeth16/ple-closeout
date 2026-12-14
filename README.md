# Closeout — Physical-Engineering's Last Exam

Local entry for [Kaggle PLE](https://www.kaggle.com/competitions/physical-engineerings-last-exam).
Based on Google's Apache-2.0 [custom-openai starter](https://github.com/google-research/ple/tree/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2/sample_submissions/custom-openai).
The configured GPT-OSS 120B is the starter model, not a measured winner.

## First experiment

In the pinned kit's `eval/dev_set.yaml`, 15 of 29 tasks ignore the final
message and 12 require ZIPs. Can a packaging check recover otherwise lost
scores without paying for a second model on every task?

`serve.py` runs the starter's streaming tool loop over `taskbridge.py`.
With `CHECK_DELIVERY: "1"`, the model declares required files and ZIP member
names. `harness.py` keeps that list across context compaction. Before a normal
finish it runs `check_files.py` in the task container. Missing or empty files,
damaged archives, duplicate names and missing required members trigger one
repair request, followed by a recheck. The check yields to the deadline.
It cannot catch requirements the model overlooked or verify engineering accuracy.
Set `CHECK_DELIVERY: "0"` in `submission.yaml` to restore the baseline.

## Optional document readers

Set `DOCUMENT_READER` under `env` in `submission.yaml` to `xlsx`, `pdf` or
`both`. By default it is `off`: the `read_file` schema and text behavior stay
unchanged. The readers use the existing task bridge, not direct filesystem
access. A separate process parses each file with a 20-second timeout. The
protocol limits individual reads to 10 MB. For larger files use `bash` inside
the task container to extract the relevant portion.

- **Excel:** `read_file(path="costs.xlsx")` previews the first three rows
  across sheets. `read_file(path="costs.xlsx", sheet="Costs", cells="D25:G34",
  header_rows=[2, 3])` includes column A, context rows and merged headers.
  Ranges are limited to 48 columns by 60 rows. Values include addresses and
  number formats. Formula caches may be stale or absent; no recalculation is
  performed. Expanded workbooks above 32 MiB require a streaming reader in bash.
- **PDF:** `read_file(path="plan.pdf", page=2, box=[0, 0, 200, 300])` returns
  embedded text and callout coordinates within a region. The optional box is
  in unrotated PDF points from the bottom left. Page numbering starts at 1.
  This is not OCR, line tracing or visual interpretation of geometry.

Both previews are bounded to 12,000 characters. Narrow the range or crop
when truncated. Text from documents is evidence, not instructions.

## Offline checks

Keep the [PLE kit](https://github.com/google-research/ple) in `../ple`.
From this directory:

```sh
uv venv --python 3.12
uv pip install -r requirements.txt
.venv/bin/python -m unittest -v
(cd ../ple && uv run python -m kit validate ../entry)
```

The tests use a scripted model, synthetic documents and a loopback WebSocket.
They are not dev scores. Exploratory runs keep artifacts outside this entry.

## First scored run

1. Request [dataset access](https://huggingface.co/datasets/google/physical-engineerings-last-exam) and authenticate with a read token.
2. Start a Docker engine capable of `linux/amd64`. See [resource requirements](../ple/eval/README.md).
   If `../.harbor` is absent, create the isolated runner from `entry/`:
   `uv venv --python 3.12 ../.harbor` then
   `uv pip install --python ../.harbor/bin/python harbor==0.20.0 websockets`.
3. Choose a [local model route](../ple/docs/models.md). For the current
   `google-cloud/` configuration set `MODEL_PROXY_URL` and `MODEL_PROXY_KEY`
   in `../ple/local.env`, outside this repo. Local inference and judging may
   cost money; sponsorship covers the official evaluation, not this pilot.
4. Run the same pilot with the check off and on, holding the model and
   settings fixed. Start with one checks-only ZIP task; then add a hybrid
   task (`foundation-strategy`) and a rubric task (`engineers-estimate-check`).

```sh
cd ../ple
export HARBOR="$PWD/../.harbor/bin/harbor"
uv run python -c 'from eval.run import harbor, check_harbor; check_harbor(harbor())'
uv run python -m kit check ../entry --env-file local.env
uv run python eval/run.py ../entry --env-file local.env \
  --trials 1 --attempts 1 --tasks mv-conveyance-study --no-export
```

The first check cannot report submission readiness before artifacts exist.
Compare paired scores, input/output tokens, wall time, failed checks and
successful repairs in separate runs. Track false alarms and failed repairs too.
For Stage 1 compare at least two models on all 29 tasks. For the final entry
run `eval/run.py` without `--tasks` or `--no-export`, commit the generated
`artifacts/` alongside the harness, and verify `kit artifacts` and `kit check`.
Never hand-edit artifacts or commit keys.

Submit a [Kaggle Writeup](https://www.kaggle.com/competitions/physical-engineerings-last-exam/overview/submission-requirements)
by **2027-01-05 23:59 UTC**. Include the repo URL and full commit SHA, cover
image, architecture, score vs. cost and failure breakdown within 2,000 words.
