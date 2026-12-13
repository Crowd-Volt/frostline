# tools tests

pr_check runs each file in its own process. To find tests that leak into later modules, run them all in one process by hand (about 30 minutes): `cd canon/stack/tools && PYTHONPATH=.:tests python3 -m unittest discover -s tests -t tests -p 'test_*.py'`.
