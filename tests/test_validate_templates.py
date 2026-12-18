"""Unit tests for validate_templates.py (standard library only: no pytest needed).

Run:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import validate_templates as vt  # noqa: E402


class FixtureMixin:
    """Writes throw-away template files into a temporary directory."""

    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, name: str, content: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content), encoding="utf-8")
        return path


CHILD = """
parameters:
  - name: required
    type: string
  - name: mode
    type: string
    default: 'a'
    values: ['a', 'b']
  - name: flag
    type: boolean
    default: false
steps:
  - script: echo ${{ parameters.required }} ${{ parameters.mode }} ${{ parameters.flag }}
"""


class RepositoryTests(unittest.TestCase):
    def test_repository_templates_are_valid(self) -> None:
        report = vt.validate(vt.pipeline_files())
        self.assertEqual(report.errors, [], "\n".join(report.errors))

    def test_repository_has_pipeline_files(self) -> None:
        names = {path.name for path in vt.pipeline_files()}
        self.assertIn("ci-cloud-workflow.yml", names)
        self.assertIn("ci-onprem-workflow.yml", names)
        self.assertIn("azure-pipelines.yml", names)


class ValidationTests(FixtureMixin, unittest.TestCase):
    def test_valid_call_passes(self) -> None:
        self.write("child.yml", CHILD)
        parent = self.write("parent.yml", """
            steps:
              - template: child.yml
                parameters:
                  required: 'x'
                  mode: 'b'
                  flag: true
            """)
        self.assertEqual(vt.validate([parent]).errors, [])

    def test_undeclared_parameter_reference(self) -> None:
        path = self.write("t.yml", """
            parameters:
              - name: known
                type: string
            steps:
              - script: echo ${{ parameters.unknown }}
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("undeclared parameter 'unknown'" in e for e in errors), errors)

    def test_bracket_parameter_reference(self) -> None:
        path = self.write("t.yml", """
            parameters:
              - name: known
                type: string
            steps:
              - script: echo ${{ parameters['missing'] }}
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("'missing'" in e for e in errors), errors)

    def test_missing_template_file(self) -> None:
        path = self.write("p.yml", """
            steps:
              - template: does-not-exist.yml
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("missing template" in e for e in errors), errors)

    def test_unknown_parameter_passed(self) -> None:
        self.write("child.yml", CHILD)
        path = self.write("p.yml", """
            steps:
              - template: child.yml
                parameters:
                  required: 'x'
                  typo: 'y'
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("unknown parameter 'typo'" in e for e in errors), errors)

    def test_required_parameter_missing(self) -> None:
        self.write("child.yml", CHILD)
        path = self.write("p.yml", """
            steps:
              - template: child.yml
                parameters:
                  mode: 'a'
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("required parameter 'required'" in e for e in errors), errors)

    def test_value_outside_allowed_list(self) -> None:
        self.write("child.yml", CHILD)
        path = self.write("p.yml", """
            steps:
              - template: child.yml
                parameters:
                  required: 'x'
                  mode: 'z'
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("mode='z'" in e for e in errors), errors)

    def test_boolean_parameter_given_string(self) -> None:
        self.write("child.yml", CHILD)
        path = self.write("p.yml", """
            steps:
              - template: child.yml
                parameters:
                  required: 'x'
                  flag: 'yes please'
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("non-boolean flag" in e for e in errors), errors)

    def test_expressions_are_not_type_checked(self) -> None:
        self.write("child.yml", CHILD)
        path = self.write("p.yml", """
            parameters:
              - name: outer
                type: boolean
                default: true
            steps:
              - template: child.yml
                parameters:
                  required: $(SomeVariable)
                  flag: ${{ parameters.outer }}
            """)
        self.assertEqual(vt.validate([path]).errors, [])

    def test_duplicate_keys_rejected(self) -> None:
        path = self.write("t.yml", """
            steps:
              - script: echo one
                displayName: first
                displayName: second
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("duplicate key" in e for e in errors), errors)

    def test_default_outside_allowed_values(self) -> None:
        path = self.write("t.yml", """
            parameters:
              - name: mode
                type: string
                default: 'c'
                values: ['a', 'b']
            steps: []
            """)
        errors = vt.validate([path]).errors
        self.assertTrue(any("default of 'mode'" in e for e in errors), errors)


class ScriptExtractionTests(FixtureMixin, unittest.TestCase):
    def test_expressions_and_macros_are_replaced(self) -> None:
        self.assertEqual(
            vt.sanitise("echo ${{ parameters.x }} $(Build.BuildId) $(date +%s)"),
            "echo TEMPLATE_EXPR AZDO_MACRO $(date +%s)",
        )

    def test_extracts_bash_azurecli_and_powershell(self) -> None:
        path = self.write("t.yml", """
            steps:
              - bash: echo hi
                displayName: Plain bash
              - task: AzureCLI@2
                inputs:
                  scriptType: bash
                  inlineScript: az version
              - task: PowerShell@2
                inputs:
                  targetType: inline
                  script: Write-Host hi
            """)
        out = self.root / "out"
        self.assertEqual(vt.extract_scripts([path], out), 3)
        self.assertEqual(len(list(out.glob("*.sh"))), 2)
        self.assertEqual(len(list(out.glob("*.ps1"))), 1)


if __name__ == "__main__":
    unittest.main()
