#!/usr/bin/env python3

import copy
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from . import validate
else:
    try:
        from scripts.research_review import validate
    except ImportError:
        import validate


REVIEW_ID = "sample-1"
POLICY = {
    "lines": {
        "a": {"stage": 1, "weight": 44},
        "b": {"stage": 2, "weight": 34},
        "c": {"stage": 3, "weight": 22},
    }
}


def make_case():
    report = {
        "a": {"m1": 0.72, "m2": 3},
        "b": {"m1": 0.43, "m2": 2},
        "c": {"m1": 0.91, "m2": 4},
    }
    preread = {
        "review_id": REVIEW_ID,
        "lines": {
            "a": {
                "stage": 1,
                "goal": "Synthetic goal for line a.",
                "weight": 44,
                "criteria": [
                    {"metric": "m1", "op": ">=", "value": 0.70},
                    {"metric": "m2", "op": "<", "value": 5},
                ],
            },
            "b": {
                "stage": 2,
                "goal": "Synthetic goal for line b.",
                "weight": 34,
                "criteria": [
                    {"metric": "m1", "op": ">", "value": 0.40},
                    {"metric": "m2", "op": "<=", "value": 2},
                ],
            },
            "c": {
                "stage": 3,
                "goal": "Synthetic goal for line c.",
                "weight": 22,
                "criteria": [
                    {"metric": "m1", "op": ">=", "value": 0.90},
                    {"metric": "m2", "op": ">", "value": 1},
                ],
            },
        },
        "evidence": {},
    }
    decision_lines = {}
    for line in POLICY["lines"]:
        preread["evidence"][line] = [
            {
                "title": f"{line} synthetic source {index}",
                "url": f"https://example.invalid/{line}/{index}",
                "locator": f"Synthetic item {index}",
                "query": f"Synthetic lookup {line} {index}",
                "finding": f"Synthetic finding {index} for line {line}.",
                "limit": f"Synthetic limit {index} for line {line}.",
                "decision": f"Keep finding {index} within its synthetic limit.",
            }
            for index in (1, 2)
        ]
        decision_lines[line] = {
            "qualified": True,
            "conclusion": f"Synthetic conclusion for line {line}.",
            "limitation": f"Synthetic limitation for line {line}.",
            "next": f"Synthetic next step for line {line}.",
        }
    decision = {
        "review_id": REVIEW_ID,
        "lines": decision_lines,
        "promote": False,
    }
    return {
        "policy": copy.deepcopy(POLICY),
        "audit": copy.deepcopy(report),
        "report": copy.deepcopy(report),
        "preread": preread,
        "decision": decision,
    }


class CaseTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="review-validate-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.case = make_case()

    def write_case(self, case=None):
        case = self.case if case is None else case
        for key, filename in (
            ("policy", "policy.json"),
            ("audit", "audit.json"),
            ("report", "report.json"),
            ("preread", "preread.json"),
            ("decision", "decision.json"),
        ):
            (self.directory / filename).write_text(
                json.dumps(case[key], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    def assert_rejected(self, fragment=None):
        with self.assertRaises(validate.ValidationProblem) as caught:
            validate.validate_directory(self.directory)
        if fragment is not None:
            self.assertIn(fragment, str(caught.exception))
        self.assertFalse((self.directory / "kb_delta.json").exists())
        return str(caught.exception)

    def assert_policy_rejected(self, policy, fragment=None):
        with self.assertRaises(validate.ValidationProblem) as caught:
            validate.validate_policy(policy)
        if fragment is not None:
            self.assertIn(fragment, str(caught.exception))
        return str(caught.exception)


class DeltaOutputTests(CaseTestCase):
    def test_success_emits_required_compact_delta(self):
        self.write_case()
        delta = validate.validate_directory(self.directory)
        self.assertEqual(
            set(delta),
            {
                "schema",
                "review_id",
                "promote",
                "goals",
                "judgments",
                "numbers",
                "summary",
                "evidence_fingerprints",
            },
        )
        self.assertEqual(delta["review_id"], REVIEW_ID)
        self.assertIs(delta["promote"], False)
        for line in POLICY["lines"]:
            self.assertEqual(delta["goals"][line], self.case["preread"]["lines"][line]["goal"])
            self.assertEqual(delta["numbers"][line], self.case["report"][line])
            self.assertIs(delta["judgments"][line]["qualified"], True)
            self.assertTrue(
                all(item["passed"] for item in delta["judgments"][line]["criteria"])
            )
            self.assertEqual(
                delta["summary"][line]["conclusion"],
                self.case["decision"]["lines"][line]["conclusion"],
            )
            fingerprint = delta["evidence_fingerprints"][line]
            self.assertEqual(fingerprint["count"], 2)
            self.assertEqual(len(fingerprint["sha256"]), 64)
            self.assertTrue(
                all(char in "0123456789abcdef" for char in fingerprint["sha256"])
            )

        expected_hash = hashlib.sha256(
            json.dumps(
                self.case["preread"]["evidence"]["a"],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        self.assertEqual(
            delta["evidence_fingerprints"]["a"]["sha256"], expected_hash
        )
        written = (self.directory / "kb_delta.json").read_text(encoding="utf-8")
        self.assertNotIn("a synthetic source 1", written)
        self.assertEqual(json.loads(written), delta)

    def test_evidence_fingerprint_tracks_changes_and_allows_extra_metadata(self):
        self.write_case()
        first = validate.validate_directory(self.directory)
        original_hash = first["evidence_fingerprints"]["c"]["sha256"]
        self.case["preread"]["evidence"]["c"][0]["id"] = "meta-1"
        self.case["preread"]["evidence"]["c"][0]["topic"] = "Synthetic metadata"
        self.write_case()
        second = validate.validate_directory(self.directory)
        self.assertNotEqual(
            second["evidence_fingerprints"]["c"]["sha256"], original_hash
        )

    def test_audit_report_difference_within_tolerance_passes(self):
        self.case["report"]["a"]["m1"] += 5e-10
        self.write_case()
        delta = validate.validate_directory(self.directory)
        self.assertEqual(
            delta["numbers"]["a"]["m1"], self.case["report"]["a"]["m1"]
        )

    def test_false_qualified_matches_a_failed_criterion_conjunction(self):
        self.case["audit"]["b"]["m1"] = 0.40
        self.case["report"]["b"]["m1"] = 0.40
        self.case["decision"]["lines"]["b"]["qualified"] = False
        self.write_case()
        delta = validate.validate_directory(self.directory)
        self.assertIs(delta["judgments"]["b"]["qualified"], False)
        self.assertEqual(
            [item["passed"] for item in delta["judgments"]["b"]["criteria"]],
            [False, True],
        )


class PolicyValidationTests(CaseTestCase):
    def test_accepts_generic_line_stage_weight_mapping(self):
        normalized = validate.validate_policy(self.case["policy"])
        self.assertEqual(tuple(normalized), ("a", "b", "c"))
        self.assertEqual(normalized["a"], {"stage": 1, "weight": 44})
        self.assertEqual(normalized["b"], {"stage": 2, "weight": 34})
        self.assertEqual(normalized["c"], {"stage": 3, "weight": 22})

    def test_rejects_malformed_policy_shapes(self):
        cases = []
        not_object = []
        cases.append(("not-object", not_object, "must be a JSON object"))
        extra_top = copy.deepcopy(self.case["policy"])
        extra_top["extra"] = True
        cases.append(("extra-top", extra_top, "wrong keys"))
        missing_lines = {"other": {}}
        cases.append(("missing-lines", missing_lines, "wrong keys"))
        empty_lines = {"lines": {}}
        cases.append(("empty-lines", empty_lines, "non-empty object"))
        blank_line = {"lines": {" ": {"stage": 1, "weight": 100}}}
        cases.append(("blank-line", blank_line, "non-empty string"))
        missing_weight = {"lines": {"a": {"stage": 1}}}
        cases.append(("missing-weight", missing_weight, "wrong keys"))
        extra_field = {
            "lines": {"a": {"stage": 1, "weight": 100, "extra": 1}}
        }
        cases.append(("extra-field", extra_field, "wrong keys"))
        for name, policy, fragment in cases:
            with self.subTest(name=name):
                self.assert_policy_rejected(policy, fragment)

    def test_rejects_illegal_stage_and_weight_values(self):
        for stage in (0, -1, True, 1.0, "1", None):
            with self.subTest(stage=stage):
                policy = copy.deepcopy(self.case["policy"])
                policy["lines"]["a"]["stage"] = stage
                self.assert_policy_rejected(policy)
        for weight in (True, False, 0, -1, "44", None):
            with self.subTest(weight=weight):
                policy = copy.deepcopy(self.case["policy"])
                policy["lines"]["a"]["weight"] = weight
                self.assert_policy_rejected(policy)
        for weight in (float("nan"), float("inf")):
            with self.subTest(weight=weight):
                policy = copy.deepcopy(self.case["policy"])
                policy["lines"]["a"]["weight"] = weight
                self.assert_policy_rejected(policy, "must be finite")

    def test_rejects_weights_that_do_not_total_100(self):
        low = copy.deepcopy(self.case["policy"])
        low["lines"]["a"]["weight"] = 43
        self.assert_policy_rejected(low, "weights must total 100")
        high = copy.deepcopy(self.case["policy"])
        high["lines"]["a"]["weight"] = 45
        self.assert_policy_rejected(high, "weights must total 100")

    def test_independent_policy_file_drives_stages_and_weights(self):
        case = make_case()
        case["policy"]["lines"]["a"].update(stage=4, weight=41)
        case["policy"]["lines"]["b"].update(stage=2, weight=36)
        case["policy"]["lines"]["c"].update(stage=3, weight=23)
        for line in ("a", "b", "c"):
            case["preread"]["lines"][line]["stage"] = case["policy"]["lines"][line][
                "stage"
            ]
            case["preread"]["lines"][line]["weight"] = case["policy"]["lines"][line][
                "weight"
            ]
        self.write_case(case)
        delta = validate.validate_directory(self.directory)
        self.assertEqual(delta["review_id"], REVIEW_ID)

    def test_directory_requires_policy_and_enforces_its_total(self):
        self.write_case()
        (self.directory / "policy.json").unlink()
        self.assert_rejected("policy.json: missing required file")

        case = make_case()
        case["policy"]["lines"]["a"]["weight"] = 43
        case["preread"]["lines"]["a"]["weight"] = 43
        self.write_case(case)
        self.assert_rejected("weights must total 100")


class ScoreValidationTests(CaseTestCase):
    def test_rejects_tampering_above_tolerance(self):
        self.case["report"]["c"]["m2"] += 2e-9
        self.write_case()
        self.assert_rejected("audit/report mismatch")

    def test_rejects_metric_key_drift(self):
        cases = []
        missing = make_case()
        del missing["report"]["b"]["m2"]
        cases.append(("missing", missing))
        extra = make_case()
        extra["audit"]["c"]["ghost"] = 1.0
        cases.append(("extra", extra))
        for name, case in cases:
            with self.subTest(name=name):
                self.write_case(case)
                self.assert_rejected("metric keys differ")

    def test_rejects_boolean_metrics(self):
        for key, value in (("audit", False), ("report", True)):
            with self.subTest(key=key, value=value):
                case = make_case()
                case[key]["a"]["m1"] = value
                self.write_case(case)
                self.assert_rejected("boolean is not allowed")

    def test_rejects_nonfinite_and_overflowing_numbers(self):
        self.write_case()
        original = json.dumps(self.case["report"], ensure_ascii=False, indent=2)
        for token in ("NaN", "Infinity", "1e400"):
            with self.subTest(token=token):
                changed = original.replace('"m1": 0.72', f'"m1": {token}', 1)
                self.assertNotEqual(changed, original)
                (self.directory / "report.json").write_text(
                    changed, encoding="utf-8"
                )
                self.assert_rejected("non-finite")

    def test_rejects_duplicate_keys_even_with_equal_values(self):
        self.write_case()
        original = json.dumps(self.case["audit"], ensure_ascii=False, indent=2)
        changed = original.replace(
            '"m1": 0.72',
            '"m1": 0.72,\n    "m1": 0.72',
            1,
        )
        self.assertNotEqual(changed, original)
        (self.directory / "audit.json").write_text(changed, encoding="utf-8")
        self.assert_rejected("duplicate JSON key")

    def test_rejects_empty_lines_missing_lines_and_extra_lines(self):
        cases = []
        empty = make_case()
        empty["audit"]["a"] = {}
        empty["report"]["a"] = {}
        cases.append(("empty", empty, "must be non-empty"))
        missing = make_case()
        del missing["audit"]["c"]
        cases.append(("missing", missing, "wrong keys"))
        extra = make_case()
        extra["report"]["unexpected"] = {"x": 1}
        cases.append(("extra", extra, "wrong keys"))
        for name, case, fragment in cases:
            with self.subTest(name=name):
                self.write_case(case)
                self.assert_rejected(fragment)


class PrereadValidationTests(CaseTestCase):
    def test_rejects_stage_weight_review_id_and_goal_errors(self):
        cases = []
        stage = make_case()
        stage["preread"]["lines"]["a"]["stage"] = 2
        cases.append(("stage", stage))
        boolean_stage = make_case()
        boolean_stage["preread"]["lines"]["a"]["stage"] = True
        cases.append(("boolean-stage", boolean_stage))
        weight = make_case()
        weight["preread"]["lines"]["b"]["weight"] = 33
        cases.append(("weight", weight))
        empty_goal = make_case()
        empty_goal["preread"]["lines"]["c"]["goal"] = "   "
        cases.append(("goal", empty_goal))
        missing_id = make_case()
        missing_id["preread"]["review_id"] = ""
        cases.append(("review-id", missing_id))
        missing_line = make_case()
        del missing_line["preread"]["lines"]["b"]
        cases.append(("missing-line", missing_line))
        for name, case in cases:
            with self.subTest(name=name):
                self.write_case(case)
                self.assert_rejected()

    def test_rejects_malformed_or_unknown_criteria(self):
        cases = []
        empty = make_case()
        empty["preread"]["lines"]["a"]["criteria"] = []
        cases.append(("empty-list", empty))
        wrong_type = make_case()
        wrong_type["preread"]["lines"]["a"]["criteria"] = {}
        cases.append(("wrong-type", wrong_type))
        bad_op = make_case()
        bad_op["preread"]["lines"]["a"]["criteria"][0]["op"] = "=="
        cases.append(("bad-op", bad_op))
        bool_value = make_case()
        bool_value["preread"]["lines"]["a"]["criteria"][0]["value"] = True
        cases.append(("bool-value", bool_value))
        string_value = make_case()
        string_value["preread"]["lines"]["b"]["criteria"][0]["value"] = "0.40"
        cases.append(("string-value", string_value))
        unknown_metric = make_case()
        unknown_metric["preread"]["lines"]["c"]["criteria"][0]["metric"] = "missing"
        cases.append(("unknown-metric", unknown_metric))
        empty_metric = make_case()
        empty_metric["preread"]["lines"]["c"]["criteria"][0]["metric"] = " "
        cases.append(("empty-metric", empty_metric))
        for name, case in cases:
            with self.subTest(name=name):
                self.write_case(case)
                self.assert_rejected()


class EvidenceValidationTests(CaseTestCase):
    def test_rejects_missing_duplicate_and_non_https_evidence(self):
        cases = []
        one = make_case()
        one["preread"]["evidence"]["a"] = one["preread"]["evidence"]["a"][:1]
        cases.append(("one-record", one))
        duplicate = make_case()
        duplicate["preread"]["evidence"]["b"][1]["url"] = duplicate["preread"][
            "evidence"
        ]["b"][0]["url"]
        cases.append(("duplicate-url", duplicate))
        http = make_case()
        http["preread"]["evidence"]["c"][1]["url"] = (
            "http://example.invalid/c/2"
        )
        cases.append(("http", http))
        no_host = make_case()
        no_host["preread"]["evidence"]["c"][1]["url"] = "https://"
        cases.append(("no-host", no_host))
        whitespace = make_case()
        whitespace["preread"]["evidence"]["c"][1]["url"] += " "
        cases.append(("whitespace-url", whitespace))
        missing_line = make_case()
        del missing_line["preread"]["evidence"]["b"]
        cases.append(("missing-line", missing_line))
        for name, case in cases:
            with self.subTest(name=name):
                self.write_case(case)
                self.assert_rejected()

    def test_rejects_missing_or_blank_evidence_fields(self):
        cases = []
        removed = make_case()
        del removed["preread"]["evidence"]["a"][0]["locator"]
        cases.append(("missing-field", removed))
        blank = make_case()
        blank["preread"]["evidence"]["b"][1]["finding"] = "  "
        cases.append(("blank-field", blank))
        wrong_type = make_case()
        wrong_type["preread"]["evidence"]["c"][0]["title"] = 12
        cases.append(("wrong-type", wrong_type))
        for name, case in cases:
            with self.subTest(name=name):
                self.write_case(case)
                self.assert_rejected("non-empty string")


class DecisionValidationTests(CaseTestCase):
    def test_rejects_qualified_disagreeing_with_criteria(self):
        failed_but_true = make_case()
        failed_but_true["audit"]["a"]["m1"] = 0.50
        failed_but_true["report"]["a"]["m1"] = 0.50
        cases = [
            ("claimed-true", failed_but_true, "disagrees with criteria conjunction")
        ]
        passed_but_false = make_case()
        passed_but_false["decision"]["lines"]["a"]["qualified"] = False
        cases.append(
            (
                "claimed-false",
                passed_but_false,
                "disagrees with criteria conjunction",
            )
        )
        non_bool = make_case()
        non_bool["decision"]["lines"]["a"]["qualified"] = 1
        cases.append(
            ("non-bool", non_bool, "must be a JSON boolean")
        )
        for name, case, fragment in cases:
            with self.subTest(name=name):
                self.write_case(case)
                self.assert_rejected(fragment)

    def test_rejects_promotion_id_mismatch_and_blank_summary(self):
        cases = []
        promoted = make_case()
        promoted["decision"]["promote"] = True
        cases.append(("promote-true", promoted, "promotion is forbidden"))
        numeric_false = make_case()
        numeric_false["decision"]["promote"] = 0
        cases.append(("promote-zero", numeric_false, "promotion is forbidden"))
        omitted = make_case()
        del omitted["decision"]["promote"]
        cases.append(("promote-missing", omitted, "explicitly false"))
        wrong_id = make_case()
        wrong_id["decision"]["review_id"] = "sample-99"
        cases.append(("review-id", wrong_id, "does not match"))
        blank = make_case()
        blank["decision"]["lines"]["b"]["limitation"] = "\t"
        cases.append(("blank", blank, "non-empty string"))
        missing = make_case()
        del missing["decision"]["lines"]["c"]["next"]
        cases.append(("missing-next", missing, "non-empty string"))
        for name, case, fragment in cases:
            with self.subTest(name=name):
                self.write_case(case)
                self.assert_rejected(fragment)


class CliTests(CaseTestCase):
    def copy_validator(self):
        target = self.directory / "validate.py"
        shutil.copy2(Path(validate.__file__), target)
        return target

    def test_cli_validates_same_directory_and_returns_zero(self):
        script = self.copy_validator()
        self.write_case()
        completed = subprocess.run(
            [sys.executable, "-B", str(script)],
            cwd=self.directory,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("OK:", completed.stdout)
        self.assertTrue((self.directory / "kb_delta.json").is_file())
        self.assertFalse((self.directory / "__pycache__").exists())

    def test_cli_failure_has_no_traceback_and_no_delta(self):
        script = self.copy_validator()
        self.case["report"]["a"]["m1"] += 1e-6
        self.write_case()
        completed = subprocess.run(
            [sys.executable, "-B", str(script)],
            cwd=self.directory,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 1)
        self.assertIn("ERROR:", completed.stderr)
        self.assertNotIn("Traceback", completed.stderr)
        self.assertFalse((self.directory / "kb_delta.json").exists())

    def test_cli_rejects_positional_arguments(self):
        script = self.copy_validator()
        completed = subprocess.run(
            [sys.executable, "-B", str(script), "extra"],
            cwd=self.directory,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("usage:", completed.stderr)
        self.assertFalse((self.directory / "kb_delta.json").exists())


class PackageImportTests(unittest.TestCase):
    def test_package_import_exposes_public_api(self):
        repository_root = Path(__file__).resolve().parents[2]
        code = (
            "from scripts.research_review import validate; "
            "print(validate.KB_SCHEMA)"
        )
        completed = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=repository_root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), validate.KB_SCHEMA)


if __name__ == "__main__":
    unittest.main(verbosity=2)
