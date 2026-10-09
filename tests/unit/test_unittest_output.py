"""unittest suites (52 of the 100 TimeMachine tasks) get counts and structured failures like pytest ones."""

from graph.utils import build_test_run_snapshot, build_test_run_summary

ASSERTION_FAILURE = """\
./work/inferelator/tests/test_data_normalization.py:174: RuntimeWarning: Precision loss occurred
  design_scipy = stats.zscore(self.expr, ddof=1)
...................sssssssssssssssssssss.............
======================================================================
FAIL: test_result_processor_random (inferelator.tests.test_workflow_multitask.TestAMuSRWorkflow.test_result_processor_random)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/usr/local/lib/python3.12/unittest/case.py", line 58, in testPartExecutor
    yield
  File "/work/inferelator/tests/test_workflow_multitask.py", line 208, in test_result_processor_random
    self.assertAlmostEqual(self.workflow.results.score, 0.37777, places=4)
AssertionError: np.float64(0.40555555555555556) != 0.37777 within 4 places (np.float64(0.027785555555555563) difference)

----------------------------------------------------------------------
Ran 412 tests in 18.211s

FAILED (failures=1, skipped=25)
/usr/local/lib/python3.12/site-packages/tables/file.py:130: UnclosedFileWarning: Closing remaining open file
"""

IMPORT_ERROR = """\
E
======================================================================
ERROR: test_transpiler (unittest.loader._FailedTest.test_transpiler)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_transpiler
Traceback (most recent call last):
  File "/usr/local/lib/python3.12/unittest/loader.py", line 396, in _find_test_path
    module = self._get_module_from_name(name)
  File "/work/tests/test_transpiler.py", line 3, in <module>
    from shortbus.components import Component
  File "/work/shortbus/components.py", line 5, in <module>
    from collections import Callable
ImportError: cannot import name 'Callable' from 'collections' (/usr/local/lib/python3.12/collections/__init__.py)


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
"""


def _snapshot(raw: str, passed: bool = False):
    return build_test_run_snapshot({"status": "success", "passed": passed, "raw_output": raw})


def test_counts_come_from_the_ran_and_failed_lines():
    snapshot = _snapshot(ASSERTION_FAILURE)

    assert (snapshot.total_tests, snapshot.passed_tests, snapshot.failed_tests) == (412, 411, 1)
    assert "no tests were executed" not in build_test_run_summary(snapshot)


def test_a_failed_assertion_is_parsed_with_its_test_id_and_repo_frame():
    [failure] = _snapshot(ASSERTION_FAILURE).failures

    assert failure.test_id == "inferelator.tests.test_workflow_multitask.TestAMuSRWorkflow.test_result_processor_random"
    assert failure.error_type == "AssertionError"
    assert failure.error_message.startswith("np.float64(0.40555555555555556) != 0.37777")
    assert (failure.file_path, failure.line_number) == ("/work/inferelator/tests/test_workflow_multitask.py", 208)


def test_an_import_error_names_the_real_cause_not_the_loader_wrapper():
    snapshot = _snapshot(IMPORT_ERROR)
    [failure] = snapshot.failures

    assert (snapshot.total_tests, snapshot.failed_tests) == (1, 1)
    assert failure.error_type == "ImportError"
    assert failure.error_message.startswith("cannot import name 'Callable' from 'collections'")
    assert (failure.file_path, failure.line_number) == ("/work/shortbus/components.py", 5)


def test_a_green_unittest_run_keeps_its_counts():
    snapshot = _snapshot("..........\n----------------------------------------------------------------------\nRan 10 tests in 0.5s\n\nOK\n", passed=True)

    assert (snapshot.total_tests, snapshot.passed_tests, snapshot.failed_tests) == (10, 10, 0)
    assert snapshot.failures == []


DOCSTRING_ERROR = """\
======================================================================
ERROR: test_add_block (blockschaltbilder.tests.bsb_test.TestBlockschaltbildBasics.test_add_block)
Test block addition.
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/blockschaltbilder/tests/bsb_test.py", line 12, in test_add_block
    bsb = Blockschaltbild()
  File "/work/blockschaltbilder/bsb.py", line 306, in __init__
    self._adj_mat = np.zeros((0, 0), dtype=np.int)
  File "/usr/local/lib/python3.12/site-packages/numpy/__init__.py", line 778, in __getattr__
    raise AttributeError(__former_attrs__[attr], name=None)
AttributeError: module 'numpy' has no attribute 'int'.

----------------------------------------------------------------------
Ran 28 tests in 0.004s

FAILED (errors=21)
"""


def test_a_test_with_a_docstring_is_parsed_too():
    """unittest prints the docstring's first line under the header (mp4096/blockschaltbilder)."""
    [failure] = _snapshot(DOCSTRING_ERROR).failures

    assert failure.test_id.endswith("TestBlockschaltbildBasics.test_add_block")
    assert failure.error_type == "AttributeError" and "has no attribute 'int'" in failure.error_message
    assert (failure.file_path, failure.line_number) == ("/work/blockschaltbilder/bsb.py", 306)


LOADER_CRASH = """\
Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "/usr/local/lib/python3.12/unittest/loader.py", line 137, in loadTestsFromName
    module = __import__(module_name)
             ^^^^^^^^^^^^^^^^^^^^^^^
  File "/work/tests/test_city_building_examples.py", line 23, in <module>
    CitySchema = marshmallow_dataclass.class_schema(City)()
  File "/work/marshmallow_dataclass/__init__.py", line 376, in field_for_schema
    return field(**metadata)
           ^^^^^^^^^^^^^^^^^
TypeError: Field.__init__() got an unexpected keyword argument 'default'
"""


def test_a_suite_that_crashes_while_loading_reports_the_crash():
    """LedgerHQ/marshmallow_dataclass: the import error ends unittest before any summary is printed."""
    [failure] = _snapshot(LOADER_CRASH).failures

    assert failure.error_type == "TypeError"
    assert failure.error_message == "Field.__init__() got an unexpected keyword argument 'default'"
    assert (failure.file_path, failure.line_number) == ("/work/marshmallow_dataclass/__init__.py", 376)


CONFTEST_IMPORT_ERROR = """\
ImportError while loading conftest '/work/tests/conftest.py'.
tests/conftest.py:3: in <module>
    from retrial.retrial.retry import RetryHandler
retrial/retrial/retry.py:61: in RetryHandler
    @asyncio.coroutine
     ^^^^^^^^^^^^^^^^^
E   AttributeError: module 'asyncio' has no attribute 'coroutine'. Did you mean: 'coroutines'?
"""


def test_a_conftest_that_fails_to_import_reports_its_error():
    """nerandell/async_retrial: pytest stops before any test report, in its own frame format."""
    [failure] = _snapshot(CONFTEST_IMPORT_ERROR).failures

    assert failure.error_type == "AttributeError"
    assert failure.error_message.startswith("module 'asyncio' has no attribute 'coroutine'")
    assert (failure.file_path, failure.line_number) == ("retrial/retrial/retry.py", 61)
