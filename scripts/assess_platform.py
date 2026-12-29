"""Offline regression report, with explicit gaps. Runs on synthetic fixtures only."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITES = {
    "knowledge": ["knowledge_retrieval_eval_baseline", "unified_knowledge_search_service"],
    "memory": ["agent_episodic_memory", "agent_episodic_memory_tool"],
    "agent_permissions": ["agent_capabilities_service", "agent_tool_governance"],
    "recovery": ["research_workflow_graph_crash_recovery", "research_workflow_interrupt_checkpoint_recovery",
                 "research_task_recovery", "restart_resume_marker_unified", "pa_restart_receipts"],
}


def summarize(cases):
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    retrieval = {}
    for case in cases:
        if case.find("error") is not None or case.find("failure") is not None:
            counts["failed"] += 1
        elif case.find("skipped") is not None:
            counts["skipped"] += 1
        else:
            counts["passed"] += 1
            for prop in case.findall("properties/property"):
                name = prop.get("name", "")
                if name.startswith(("bm25_top5_", "hybrid_top5_", "auto_top5_")):
                    retrieval[name] = int(prop.get("value"))
    return {**counts, **retrieval}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-semantic", action="store_true", help="Fail if real hybrid or auto results are absent")
    parser.add_argument("--prepare-model", action="store_true",
                        help="Allow model download for this run and require real semantic results")
    args = parser.parse_args()
    files = {f"tests/test_{name}.py": group for group, names in SUITES.items() for name in names}
    with tempfile.TemporaryDirectory(prefix="platform-assessment-") as folder:
        env = os.environ.copy()
        if args.prepare_model:
            # A separate process releases the model before pytest loads it.
            if not env.get("VIBELUTION_KNOWLEDGE_MODEL_CACHE"):
                env["VIBELUTION_KNOWLEDGE_MODEL_CACHE"] = str(Path(folder) / "model-cache")
                env["HF_HOME"] = str(Path(folder) / "huggingface")
            prepare = subprocess.run([
                sys.executable, "-c", "import os; from core.web.services import knowledge_embeddings as e; "
                "e.prepare(cache_dir=os.environ['VIBELUTION_KNOWLEDGE_MODEL_CACHE'])",
            ], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if prepare.returncode:
                print("Unable to prepare the embedding model. Check the cache and model source.", file=sys.stderr)
                return 1
        env["HF_HUB_OFFLINE"] = "1"
        xml = Path(folder) / "result.xml"
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-o", "junit_family=legacy",
                                 f"--junitxml={xml}", *files], cwd=ROOT, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not xml.is_file():
            print("No test report. Check the project Python environment.", file=sys.stderr)
            return 1
        cases = ET.parse(xml).findall(".//testcase")
        report = {key: summarize(c for c in cases if files.get(c.get("file", "").replace("\\", "/")) == key)
                  for key in SUITES}
    print(json.dumps({"scope":"offline_fixtures", "groups":report}, indent=2))
    if args.require_semantic or args.prepare_model:
        if not all(report["knowledge"].get(f"{mode}_top5_colloquial_total") for mode in ("hybrid", "auto")):
            print("Real semantic checks did not complete. Set VIBELUTION_KNOWLEDGE_MODEL_CACHE or use --prepare-model.",
                  file=sys.stderr)
            return 1
    return int(bool(result.returncode) or any(not group["passed"] or group["failed"] for group in report.values()))


if __name__ == "__main__":
    raise SystemExit(main())
