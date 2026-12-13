from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evaluate import LlamaCpp, evaluate, load_cases, run_case, summarize


class DiagnosisEvaluation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases, _ = load_cases()
        cls.cases = {case["id"]: case for case in cases}

    def test_deadline_boundary_uses_worker_routing(self):
        result = run_case(self.cases["ambiguous-network-late-pass"])
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["timeline"], ["waiting_for_rerun", "ignored_event", "rerun_timeout"])
        self.assertEqual(list(result["logs"]), ["initial"])

    def test_evidence_metrics_measure_selection_and_citations_separately(self):
        result = run_case(self.cases["cleanup-after-test-failure"])
        summary = summarize([result])
        self.assertEqual(summary["diagnoses"], 2)
        self.assertEqual(summary["correct_diagnoses"], 1)
        self.assertEqual(summary["evidence"], {
            "expected": 3, "selected": 4, "relevant": 3,
            "cited": 1, "relevant_citations": 1,
        })
        self.assertEqual(summary["reviewed_cases"], 1)
        self.assertEqual(summary["expected_reviews"], 0)
        self.assertEqual(summary["unnecessary_reviews"], 1)
        self.assertEqual(summary["missed_reviews"], 0)
        self.assertEqual(summary["correct_routes"], 0)

    def test_model_fallbacks_do_not_count_as_model_logs(self):
        class Model:
            mode = "test"
            model = "invalid-citation"

            def __call__(self, instruction, data, schema):
                return {"line_ids": [999]}

        result = evaluate([self.cases["http-assertion-repeat"]], Model())
        self.assertEqual(result["summary"]["diagnoses"], 2)
        self.assertEqual(result["summary"]["model_logs"], 0)
        self.assertEqual(result["summary"]["fallbacks"], 2)
        self.assertEqual(result["cases"][0]["status"], "repeated_failure")

    def test_llama_cpp_empty_response_falls_back(self):
        case = self.cases["pytest-blank-line-pass"]
        with patch("ci_inbox.providers.urlopen", return_value=BytesIO(b'{"choices": []}')):
            result = run_case(case, LlamaCpp("empty-choices"))
        self.assertTrue(result["logs"]["initial"]["fallback"])
        self.assertEqual(result["logs"]["initial"]["mode"], "baseline")

    def test_same_log_window_and_worker_for_both_strategies(self):
        calls = []
        class Model:
            mode = model = "test"
            def __call__(self, instruction, data, schema):
                calls.append(data)
                if "label" in schema["properties"]:
                    return {"label": "test_failure", "line_ids": [3]}
                return {"line_ids": [3]}

        cases = [self.cases["pytest-blank-line-pass"]]
        single = evaluate(cases, Model(), single_pass=True)
        two = evaluate(cases, Model())
        self.assertEqual((single["calls"], two["calls"]), (1, 2))
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(list(calls[2]), [3])
        self.assertEqual(single["cases"], two["cases"])
        self.assertEqual(two["summary"]["correct_routes"], 1)

    def test_exit_code_alone_cannot_confirm_a_repeated_cause(self):
        class Model:
            mode = model = "test"
            def __call__(self, instruction, data, schema):
                return {"label": "runner_error", "line_ids": [2]}

        for single in (True, False):
            case = run_case(self.cases["unknown-then-runner"], Model(), single_pass=single)
            self.assertEqual(case["logs"]["initial"]["label"], "unknown")
            self.assertEqual(case["logs"]["rerun"]["label"], "runner_error")
            self.assertEqual(case["status"], "needs_review")

    def test_load_cases_rejects_a_non_object_rerun(self):
        case = {**self.cases["pytest-blank-line-pass"], "rerun": []}
        with TemporaryDirectory() as directory:
            dataset = Path(directory) / "fixtures.json"
            dataset.write_text(json.dumps([case]))
            with self.assertRaisesRegex(ValueError, "must provide a rerun object or null"):
                load_cases(dataset)
