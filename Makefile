# Model runs need AWS credentials with Bedrock access:
#   export AWS_PROFILE=portfolio AWS_REGION=us-west-2
# Recorded traces ship as one archive (bench/results/raw is about 46 MB unpacked)
.PHONY: traces pack-traces install test lint data baselines bench-pilot bench replay summarize readme ui serve all

install:
	uv sync --all-extras

test:
	uv run ruff check .
	uv run pytest -q

lint:
	uv run ruff check .

# Pinned HF snapshot of RCAEval RE2-OB (about 0.9 GB), checksums verified against bench/data_manifest.json
data:
	uv run python bench/download_data.py --verify

baselines:
	uv run python bench/run_baselines.py
	uv run python bench/checker_calibration.py

# 5 dev cases, one run each, on every model arm: for the cost estimate
bench-pilot:
	uv run python bench/run_bench.py --split dev --repeats 1 --budget 1 \
	  --arms agent-haiku-5.5,agent-sonnet-5.5,agent-qwen3-235b,single-shot-sonnet-5.5 \
	  --cases re2ob_checkoutservice_cpu_1,re2ob_currencyservice_delay_1,re2ob_emailservice_mem_1,re2ob_productcatalogservice_loss_1,re2ob_recommendationservice_socket_1

# Test split, k=3. Resumes: traces already on disk are skipped.
bench:
	uv run python bench/run_bench.py --split test --repeats 3 --budget 3 --arms agent-haiku-5.5,single-shot-haiku-5.5,agent-haiku-5.5-noscan
	uv run python bench/run_bench.py --split test --repeats 3 --budget 9 --arms agent-sonnet-5.5
	uv run python bench/run_bench.py --split test --repeats 3 --budget 3 --arms agent-qwen3-235b
	uv run python bench/run_bench.py --split test --repeats 1 --budget 2 --arms single-shot-sonnet-5.5
	$(MAKE) replay summarize

replay:
	uv run python bench/run_replay.py determinism
	uv run python bench/run_replay.py fork --arm agent-sonnet-5.5 --max 20 --budget 1

summarize:
	uv run python bench/summarize.py
	uv run python bench/render_readme.py
	uv run python bench/export_ui.py

serve:
	uv run uvicorn rca_agent.api:app --port 8000

traces:
	tar xzf bench/results/raw_traces.tar.gz

pack-traces:
	tar czf bench/results/raw_traces.tar.gz bench/results/raw bench/results/raw_pilot bench/results/dev_history
