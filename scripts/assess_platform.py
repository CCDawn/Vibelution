"""Offline regression report, with explicit gaps. Runs on synthetic fixtures only."""
from __future__ import annotations

import json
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
                if name.startswith(("bm25_top5_", "hybrid_top5_")):
                    retrieval[name] = int(prop.get("value"))
    return {**counts, **retrieval}


def main():
    files = {f"tests/test_{name}.py": group for group, names in SUITES.items() for name in names}
    with tempfile.TemporaryDirectory(prefix="platform-assessment-") as folder:
        xml = Path(folder) / "result.xml"
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-o", "junit_family=legacy",
                                 f"--junitxml={xml}", *files], cwd=ROOT,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not xml.is_file():
            print("No test report. Check the project Python environment.", file=sys.stderr)
            return 1
        cases = ET.parse(xml).findall(".//testcase")
        report = {key: summarize(c for c in cases if files.get(c.get("file", "").replace("\\", "/")) == key)
                  for key in SUITES}
    print(json.dumps({"scope":"offline_fixtures", "groups":report}, indent=2))
    return int(bool(result.returncode) or any(not group["passed"] or group["failed"] for group in report.values()))


if __name__ == "__main__":
    raise SystemExit(main())
