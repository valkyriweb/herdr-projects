import home_guard
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mods" / "tasks" / "bin"))

from shepherdr_task import github as gh_mod


class TestGitHubRateLimitGuard(unittest.TestCase):
    def test_rate_limited_errors_are_never_classified_as_denied(self):
        for msg in (
            "HTTP 403: API rate limit exceeded for user ID 123",
            "GraphQL: You have exceeded a secondary rate limit",
            "HTTP 429: Too Many Requests",
            "HTTP 403: abuse detection mechanism triggered",
        ):
            self.assertTrue(gh_mod.rate_limited(msg), msg)
            self.assertFalse(gh_mod.denied(msg), msg)

    def test_permission_denials_still_trigger_rest_fallback(self):
        for msg in (
            "Resource not accessible by integration",
            "You must have permission to read checks",
            "insufficient scope for statusCheckRollup",
        ):
            self.assertFalse(gh_mod.rate_limited(msg), msg)
            self.assertTrue(gh_mod.denied(msg), msg)

    def test_pr_view_short_circuits_on_rate_limit_without_amplifying(self):
        calls = []

        def fake_gh(*args):
            calls.append(args)
            return False, "", "HTTP 403: API rate limit exceeded"

        with mock.patch.object(gh_mod, "gh", side_effect=fake_gh):
            result = gh_mod.pr_view({"pr": {"number": 42, "repo": "owner/repo"}})

        self.assertIsNone(result)
        self.assertEqual(len(calls), 1, "rate-limited pr_view must not issue fallback gh calls")


if __name__ == "__main__":
    unittest.main()
