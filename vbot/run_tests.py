import unittest

if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromNames(['test_gateway', 'test_http', 'test_runtime'])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
