"""Evaluation pipeline: run benchmark tasks under each observation condition and compare them.

- tasks.py loads benchmark manifests from tasks/ and rejects anything the pipeline cannot run.
- setup.py opens each task's start tabs, serving local sites when needed.
- grading.py scores the final browser state with OSWorld's metrics (osworld_metrics.py).
- runner.py runs task x condition x trial sweeps and appends results.jsonl.
- metrics.py turns results and trace events into the report's cost and accuracy metrics.
"""
