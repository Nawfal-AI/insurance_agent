"""Log a saved eval report (retrieval or agent) to MLflow. Replaces the old script that logged hard-coded numbers.

    python -m evals.log_to_mlflow evals/reports/agent_*.json
"""
import json
import sys

import mlflow

mlflow.set_tracking_uri("sqlite:///mlruns.db")
mlflow.set_experiment("insurance-agent-eval")
for path in sys.argv[1:]:
    rep = json.load(open(path))
    with mlflow.start_run(run_name=path.split("/")[-1]):
        mlflow.log_params({k: rep[k] for k in ("provider", "model", "embedder", "config_version", "prompt_version") if k in rep})
        mlflow.log_metrics({k: v for k, v in rep["metrics"].items() if isinstance(v, (int, float))})
        mlflow.log_artifact(path)
        print("logged", path)
